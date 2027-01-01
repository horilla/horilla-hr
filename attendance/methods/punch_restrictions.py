"""
Whether an employee may punch from where they are: the company's location sites, its IP networks, and the
treatment that says how the two are combined.

One place decides for the web views and the mobile API, so they cannot drift apart. A company that has only
the rows that existed before multiple locations, networks and treatments is decided exactly as it always was,
except that the network is checked on mobile punches too, unless the company switched that off.

* **Check-in switch.** Nobody punches, on the web or in the app, while check-in/check-out is switched off for the
  company (attendance devices, imports and the automatic check-out do not ask here).
* **Location.** The company's default fence, while it is switched on, covers the whole company. The company's
  locations count for the employees they reach (see ``PunchScopedModel``). An employee that no site reaches
  is not restricted by location; one that some site reaches must be inside any one of them.
* **Network.** The same, for the company's default IP list (while it is switched on) and its networks.
* **Treatment.** The most specific one that reaches the employee: named on it, then through a group, then the
  whole company; between equals the strictest wins. With none, every active restriction must be met.
"""

import ipaddress
import logging
from dataclasses import dataclass

from django.core.exceptions import ObjectDoesNotExist
from django.db import transaction
from django.db.models import prefetch_related_objects
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from base.models import (
    AllowedNetwork,
    AttendanceAllowedIP,
    PunchScopedModel,
    PunchTreatment,
    split_networks,
)

logger = logging.getLogger(__name__)

SWITCHED_OFF = "switched_off"
SWITCHED_OFF_MESSAGE = gettext_lazy(
    "The attendance check-in/check-out feature has not been enabled for your company."
)
OUTSIDE = "outside"
UNVERIFIED = "unverified"
NETWORK = "network"
NEITHER = "neither"

WEB = "web"
MOBILE = "mobile"


@dataclass(frozen=True)
class PunchDecision:
    allowed: bool
    reason: str = ""
    # every check that was not met (``reason`` is the first, or NEITHER when none of several could be met)
    failed: tuple = ()


ALLOWED = PunchDecision(True)

# Most to least strict, for choosing between treatments that are equally specific.
_STRICTNESS = [
    PunchTreatment.ALL,
    PunchTreatment.LOCATION_ONLY,
    PunchTreatment.NETWORK_ONLY,
    PunchTreatment.ANY,
    PunchTreatment.NONE,
]


def has_company(employee):
    """
    Whether the employee belongs to a company (through their work information). One that does not is never
    restricted by a place or a network: there is no company whose rules could reach them.
    """
    try:
        work = employee.employee_work_info
    except ObjectDoesNotExist:
        return False  # an employee with no work information has no company
    except AttributeError:
        return True  # not an employee record: whoever passed it has already placed it in a company
    return getattr(work, "company_id_id", None) is not None


def check_in_enabled(*companies):
    """
    Whether checking in and out is switched on for every one of ``companies`` (``None`` is the setting without
    a company, also used by a company that has no setting of its own). It is on until somebody switches it off.
    """
    from attendance.models import AttendanceGeneralSetting

    settings = AttendanceGeneralSetting.objects.entire()
    for company in companies:
        row = settings.filter(company_id=company).first() if company else None
        row = row or settings.filter(company_id__isnull=True).first()
        if row is not None and not row.enable_check_in:
            return False
    return True


def _own_company(employee, default):
    """The company the employee works in; ``default`` for somebody whose company is not known."""
    if employee is None or not has_company(employee):
        return default
    get_company = getattr(employee, "get_company", None)
    return get_company() if get_company else default


def _covers(rule, employee):
    """An employee we cannot identify is reached only by what applies to the whole company."""
    if employee is None:
        return not rule.is_assigned()
    return rule.applies_to(employee)


def _specificity(treatment, employee):
    if employee is not None and treatment.assigned_directly(employee):
        return 3
    return 2 if treatment.is_assigned() else 1


def _rules(model, company, **filters):
    """The active rules of ``model`` that belong to ``company``, assignments loaded in bulk."""
    if company is None:
        return []
    return list(
        model.objects.entire()
        .filter(company_id=company, is_active=True, **filters)
        .prefetch_related(*PunchScopedModel.PREFETCH)
    )


def resolve_treatment(employee, company):
    """
    The treatment that applies to ``employee`` in ``company``: the one set for the employee, else the most
    specific rule that reaches them, else the default (any one active restriction is enough). The one set for the
    employee says only how the checks are combined; whether the network is checked on mobile and whether a face is
    asked for stay as the rule says.
    """
    own = getattr(employee, "punch_treatment", None) if employee is not None else None
    covering = [t for t in _rules(PunchTreatment, company) if _covers(t, employee)]
    rule = (
        min(
            covering,
            key=lambda t: (-_specificity(t, employee), _STRICTNESS.index(t.mode), t.pk),
        )
        if covering
        else PunchTreatment(mode=PunchTreatment.DEFAULT_MODE)
    )
    if own is not None:
        return PunchTreatment(
            mode=own.mode,
            check_ip_on_mobile=rule.check_ip_on_mobile,
            face_mode=rule.face_mode,
        )
    return rule


def network_checked_on_mobile(company):
    """The switch of the IP Restriction page: no treatment of the company leaves mobile punches out."""
    return all(t.check_ip_on_mobile for t in _rules(PunchTreatment, company))


def set_network_checked_on_mobile(company, checked):
    """
    Save that switch, for the whole company: on every treatment, and on one for the whole company, which is made
    when there is none and treats everybody as before.
    """
    with transaction.atomic():
        rules = _rules(PunchTreatment, company)
        for rule in rules:
            if rule.check_ip_on_mobile != checked:
                rule.check_ip_on_mobile = checked
                rule.save()
        if not any(not rule.is_assigned() for rule in rules):
            PunchTreatment.objects.create(
                company_id=company,
                mode=PunchTreatment.DEFAULT_MODE,
                check_ip_on_mobile=checked,
            )


def _fence_reaches(fence, employee):
    """The default fence covers the whole company unless it was narrowed to some of its employees."""
    scope = getattr(fence, "scope", None)
    if scope is None:
        return True
    prefetch_related_objects([scope], *PunchScopedModel.PREFETCH)
    return _covers(scope, employee)


def location_sites(employee, company, clock_out=False):
    """
    The places the employee may punch from, as ``(name, latitude, longitude, radius, unrestricted_out)``: the
    company's default fence (while it is on and reaches them) and the locations that reach them. Empty when no
    site does. For a check out (``clock_out``) the places that do not restrict checking out are left out.
    """
    from geofencing.models import GeoFencing, GeoLocation

    if company is None or (employee is not None and not has_company(employee)):
        # no company to take sites from, or an employee with none: nothing to enforce
        return []
    sites = []
    fence = GeoFencing.for_company(company)
    if fence is not None and fence.start and _fence_reaches(fence, employee):
        scope = getattr(fence, "scope", None)
        sites.append(
            (
                str(_("Default Location")),
                fence.latitude,
                fence.longitude,
                fence.radius_in_meters,
                bool(scope and scope.unrestricted_out),
            )
        )
    for site in _rules(GeoLocation, company):
        if _covers(site, employee):
            sites.append(
                (
                    site.name,
                    site.latitude,
                    site.longitude,
                    site.radius_in_meters,
                    site.unrestricted_out,
                )
            )
    if clock_out:
        sites = [site for site in sites if not site[4]]
    return sites


def location_required_on_mobile(employee, company):
    """True when a mobile punch of this employee is checked against their sites (their treatment asks for it)."""
    return resolve_treatment(employee, company).mode in (
        PunchTreatment.ALL,
        PunchTreatment.ANY,
        PunchTreatment.LOCATION_ONLY,
    )


def _location_state(employee, company, latitude, longitude, clock_out=False):
    """``None`` when no site restricts the employee, else ``(passed, reason)``."""
    from geopy.distance import geodesic

    sites = [
        (lat, lon, radius)
        for _name, lat, lon, radius, _out in location_sites(
            employee, company, clock_out
        )
    ]
    if not sites:
        return None
    try:
        here = (float(latitude), float(longitude))
    except (TypeError, ValueError):
        return False, UNVERIFIED
    if not (-90 <= here[0] <= 90 and -180 <= here[1] <= 180):
        # a nonsense coordinate must not reach the distance maths, nor read as "inside"
        return False, UNVERIFIED
    inside = any(
        geodesic((lat, lon), here).meters <= radius for lat, lon, radius in sites
    )
    return inside, "" if inside else OUTSIDE


def tracks_gps(employee):
    """Whether the company of the employee keeps the coordinates of a punch."""
    from attendance.methods.location import get_gps_settings

    return bool(
        get_gps_settings(employee.get_company() if employee is not None else None)[0]
    )


def punch_place(employee, latitude=None, longitude=None, location=""):
    """
    Where a punch was made, for the punch log: ``{"location", "latitude", "longitude"}``. The coordinates are kept
    as sent when they are real ones and the company tracks GPS; otherwise only the place is. With geofencing on and the punch inside a site, the site's title is the
    location (the first one that holds it); a ``location`` given by the caller, such as a device's, is kept as it is.
    """
    place = {"location": location or "", "latitude": None, "longitude": None}
    try:
        here = (float(latitude), float(longitude))
    except (TypeError, ValueError):
        return place
    if not (-90 <= here[0] <= 90 and -180 <= here[1] <= 180):
        return place
    if tracks_gps(employee):
        place["latitude"], place["longitude"] = here
    if not place["location"]:
        try:
            from geopy.distance import geodesic

            company = employee.get_company() if employee is not None else None
            for name, lat, lon, radius, _out in location_sites(employee, company):
                if geodesic((lat, lon), here).meters <= radius:
                    place["location"] = str(name)
                    break
        except Exception:
            logger.exception(
                "Could not name the site of a punch for employee %s",
                getattr(employee, "pk", None),
            )
    return place


def network_entries(employee, ip_company, company, clock_out=False):
    """
    ``(entries, restricted)``: the addresses and ranges the employee may punch from, and whether any network rule
    restricts them at all (an employee with no company is never restricted).
    """
    if employee is not None and not has_company(employee):
        return [], False
    entries = []
    rule = AttendanceAllowedIP.objects.filter(company_id=ip_company).first()
    data = (rule.additional_data or {}) if rule is not None else {}
    if (
        rule is not None
        and rule.is_enabled
        and not (clock_out and data.get("unrestricted_out"))
    ):
        entries += list(data.get("allowed_ips", []))
        restricted = True
    else:
        restricted = False
    for network in _rules(AllowedNetwork, company):
        if _covers(network, employee) and not (clock_out and network.unrestricted_out):
            entries += split_networks(network.network)
            restricted = True
    return list(dict.fromkeys(entries)), restricted


def ip_on_networks(ip, entries):
    """Whether ``ip`` is on one of ``entries`` (addresses and ranges); an entry or address that does not parse is not."""
    for entry in entries:
        try:
            if ipaddress.ip_address(ip) in ipaddress.ip_network(entry, strict=False):
                return True
        except ValueError:
            continue
    return False


def locate(employee, company, latitude, longitude):
    """
    Where a position stands against the employee's places: ``has_position`` (the coordinates were usable),
    ``inside`` (None when there is nothing to say), and the ``site`` that is nearest, or the deepest one the
    position is inside, with its ``distance_m`` from the centre.
    """
    from geopy.distance import geodesic

    sites = location_sites(employee, company)
    try:
        here = (float(latitude), float(longitude))
    except (TypeError, ValueError):
        here = None
    if here is not None and not (-90 <= here[0] <= 90 and -180 <= here[1] <= 180):
        here = None
    answer = {
        "has_position": here is not None,
        "inside": None,
        "site": "",
        "distance_m": None,
    }
    if here is None or not sites:
        return answer
    measured = [
        (geodesic(here, (lat, lon)).meters, radius, name)
        for name, lat, lon, radius, _out in sites
    ]
    inside = [m for m in measured if m[0] <= m[1]]
    nearest = min(inside or measured, key=lambda m: m[0] - m[1])
    answer.update(
        inside=bool(inside), site=nearest[2], distance_m=int(round(nearest[0]))
    )
    return answer


def in_ip_restriction(employee, ip_company, company):
    """
    Whether an active network rule applies to ``employee`` and their treatment looks at the network at all:
    the case where the address a person punches from can decide the punch, so showing it is useful.
    """
    if employee is None:
        return False
    mode = resolve_treatment(employee, company).mode
    if mode not in (
        PunchTreatment.ALL,
        PunchTreatment.ANY,
        PunchTreatment.NETWORK_ONLY,
    ):
        return False
    return network_entries(employee, ip_company, company)[1]


def _network_state(employee, ip_company, company, ip, clock_out=False):
    """``None`` when no network list restricts the employee, else ``(passed, reason)``."""
    entries, restricted = network_entries(employee, ip_company, company, clock_out)
    if not restricted:
        return None
    # read only now that a rule needs it: working out the caller's address is not free, and a company
    # with no network rule must never depend on it
    ip = ip() if callable(ip) else ip
    return (True, "") if ip_on_networks(ip, entries) else (False, NETWORK)


def evaluate_punch(
    employee,
    *,
    fence_company,
    ip_company,
    latitude=None,
    longitude=None,
    ip=None,
    channel=WEB,
    clock_out=False
):
    """
    Decide a punch. ``fence_company`` is the employee's company, whose sites, networks and treatments apply
    (the one selected, else the employee's own); ``ip_company`` picks the default IP list (``None`` is the list
    without a company).
    ``ip`` is the caller's address, or a function that returns it, called only if a network rule is checked.
    ``clock_out`` is True for a check out: the places and networks that do not restrict checking out are then
    not checked.
    """
    if not check_in_enabled(ip_company, _own_company(employee, ip_company)):
        return PunchDecision(False, SWITCHED_OFF, (SWITCHED_OFF,))
    treatment = resolve_treatment(employee, fence_company)
    mode = treatment.mode
    if mode == PunchTreatment.NONE:
        return ALLOWED

    states = []
    # the network first: a punch that fails both is refused for the network, as it always was
    if mode in (
        PunchTreatment.ALL,
        PunchTreatment.ANY,
        PunchTreatment.NETWORK_ONLY,
    ) and (channel == WEB or treatment.check_ip_on_mobile):
        states.append(
            _network_state(employee, ip_company, fence_company, ip, clock_out)
        )
    if mode in (PunchTreatment.ALL, PunchTreatment.ANY, PunchTreatment.LOCATION_ONLY):
        states.append(
            _location_state(employee, fence_company, latitude, longitude, clock_out)
        )
    active = [state for state in states if state is not None]
    if not active:
        return ALLOWED

    if mode == PunchTreatment.ANY:
        if any(passed for passed, _reason in active):
            return ALLOWED
        reasons = tuple(why for _passed, why in active)
        return PunchDecision(
            False, reasons[0] if len(active) == 1 else NEITHER, reasons
        )
    failed = tuple(why for passed, why in active if not passed)
    if failed:
        return PunchDecision(False, failed[0], failed)
    return ALLOWED
