"""
Link Users: match the users the ZK devices hold to employees, across every device at once.

The employees are the rows and each device a column. A user is suggested for an employee by, in this order, the
badge ID that is the user ID, the same user ID being linked to that employee on another device, or the same name.
A user that more than one employee could be is never guessed, and an employee has one user on a device.
"""

import logging
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

from django.db import transaction
from django.utils.translation import gettext as _

from biometric.models import BiometricDevices, BiometricEmployees, BiometricUnlinkedUser
from employee.models import Employee

logger = logging.getLogger(__name__)

BADGE, USER_ID, NAME = "badge", "user_id", "name"
RANK = (BADGE, USER_ID, NAME)


def normal(text):
    """A name as compared: lower case, one space between words."""
    return " ".join((text or "").lower().split())


def read_users(devices):
    """Each device's users as {device pk: [(uid, user ID, name)], or None when it could not be read}, read side by side."""
    from biometric.views import zk_device_users

    def one(device):
        try:
            return device.pk, [
                (uid, user_id, name or "")
                for uid, user_id, name, _fingers in zk_device_users(device)
            ]
        except Exception:
            logger.error("Could not read the users of %s", device.name, exc_info=True)
            return device.pk, None

    with ThreadPoolExecutor(max_workers=max(1, min(8, len(devices)))) as pool:
        return dict(pool.map(one, devices))


def suggest(employees, devices, users, links):
    """
    Who each free device user most likely is.

    Parameters:
        employees: (pk, full name, badge ID) of the active employees.
        devices: the devices, in column order.
        users: {device pk: [(uid, user ID, name)] or None}.
        links: (employee pk, device pk, user ID) of what is linked already.

    Returns:
        {(employee pk, device pk): (user ID, how it was matched, a note)}; one user at most for an employee on a device.
    """
    names = {device.pk: device.name for device in devices}
    linked_on = defaultdict(set)  # device pk -> user IDs linked there
    linked_as = defaultdict(
        lambda: defaultdict(set)
    )  # user ID -> {employee pk: device pks}
    for employee, device, user_id in links:
        linked_on[device].add(user_id)
        linked_as[user_id][employee].add(device)
    active = {pk for pk, _name, _badge in employees}
    by_badge, by_name = defaultdict(set), defaultdict(set)
    for pk, name, badge in employees:
        if badge:
            by_badge[badge].add(pk)
        if normal(name):
            by_name[normal(name)].add(pk)
    found = {}
    for device in devices:
        rows = users.get(device.pk)
        if rows is None:
            continue
        claims = defaultdict(list)  # employee pk -> [(rank, user ID, how, note)]
        present = {user_id for _uid, user_id, _name in rows}
        settled = {
            pk for pk, dev, user_id in links if dev == device.pk and user_id in present
        }  # one user per device
        for _uid, user_id, name in rows:
            if user_id in linked_on[device.pk]:
                continue
            how, note = BADGE, ""
            owners = by_badge.get(user_id, set())
            if not owners:
                how, owners = USER_ID, {
                    pk for pk in linked_as.get(user_id, {}) if pk in active
                }
                note = next(
                    (
                        names[d]
                        for pk in owners
                        for d in sorted(linked_as[user_id][pk], key=str)
                        if d in names
                    ),
                    "",
                )
            if not owners and normal(name):
                how, owners, note = NAME, by_name.get(normal(name), set()), ""
            if (
                len(owners) == 1 and next(iter(owners)) not in settled
            ):  # nobody, or more than one, is not a guess
                claims[next(iter(owners))].append((RANK.index(how), user_id, how, note))
        for pk, mine in claims.items():
            best = [claim for claim in mine if claim[0] == min(c[0] for c in mine)]
            if len(best) == 1:
                found[(pk, device.pk)] = best[0][1:]
    return found


def build(devices):
    """Everything the Link Users grid needs, as plain data for the page."""
    users = read_users(devices)
    links = list(
        BiometricEmployees.objects.filter(
            device_id__in=[d.pk for d in devices]
        ).values_list("employee_id_id", "device_id_id", "user_id")
    )
    people = [
        (pk, " ".join(part for part in (first, last) if part), badge or "")
        for pk, first, last, badge in Employee.objects.filter(
            is_active=True
        ).values_list("pk", "employee_first_name", "employee_last_name", "badge_id")
    ]
    found = suggest(people, devices, users, links)
    held = {
        d.pk: {user_id: name for _uid, user_id, name in users.get(d.pk) or []}
        for d in devices
    }
    linked_users = defaultdict(set)
    owner_of = defaultdict(dict)  # device pk -> {user ID: employee name}
    called = {pk: name for pk, name, _badge in people}
    mine = defaultdict(lambda: defaultdict(list))
    for employee, device, user_id in links:
        linked_users[device].add(user_id)
        owner_of[device].setdefault(user_id, called.get(employee, ""))
        mine[employee][str(device)].append(
            [user_id, held.get(device, {}).get(user_id, "")]
        )
    columns = [
        {
            "id": str(device.pk),
            "name": device.name,
            "ip": device.machine_ip,
            "offline": users.get(device.pk) is None,
            "users": [
                [user_id, name]
                for _uid, user_id, name in users.get(device.pk) or []
                if user_id not in linked_users[device.pk]
            ],
            "taken": [
                [user_id, name, owner_of[device.pk][user_id]]
                for _uid, user_id, name in users.get(device.pk) or []
                if user_id in linked_users[device.pk]
            ],
        }
        for device in devices
    ]
    how_text = {BADGE: _("Badge ID"), NAME: _("Same Name")}
    rows = []
    for pk, name, badge in people:
        suggested = {}
        for device in devices:
            found_one = found.get((pk, device.pk))
            if found_one:
                user_id, how, note = found_one
                suggested[str(device.pk)] = [
                    user_id,
                    how,
                    how_text.get(how)
                    or _("Same User ID On %(device)s") % {"device": note},
                ]
        rows.append(
            {
                "id": pk,
                "name": name,
                "badge": badge,
                "links": dict(mine.get(pk, {})),
                "sug": suggested,
            }
        )
    rows.sort(key=lambda r: (not r["sug"], bool(r["links"]), r["name"].lower()))
    return {"devices": columns, "employees": rows}


def choices(sent):
    """The links or unlinks the page sent, as (device, employee pk, user ID); anything else is None in the list."""
    found = []
    for item in sent if isinstance(sent, list) else []:
        employee = str(item.get("employee")) if isinstance(item, dict) else ""
        user_id = item.get("user_id") if isinstance(item, dict) else None
        if employee.isdecimal() and len(employee) < 10 and user_id:
            found.append((str(item.get("device")), int(employee), str(user_id)))
        else:
            found.append(None)
    return found


def release(devices, unlinks):
    """Remove the links the page let go of (see ``choices``); the devices are not touched. Returns how many."""
    by_id = {str(device.pk): device for device in devices}
    gone = 0
    for item in filter(None, unlinks):
        device, employee, user_id = by_id.get(item[0]), item[1], item[2]
        if device is None:
            continue
        removed = BiometricEmployees.objects.filter(
            device_id=device, employee_id_id=employee, user_id=user_id
        ).delete()[0]
        if removed:
            BiometricUnlinkedUser.objects.get_or_create(
                device_id=device, user_id=user_id
            )
        gone += removed
    return gone


def users_held(devices, links):
    """{device pk: {user ID: uid}} of the devices the links name; a device that cannot be read is left out."""
    from biometric.views import zk_device_users

    named = {link[0] for link in links if link}
    held = {}
    for device in devices:
        if str(device.pk) not in named:
            continue
        try:
            held[device.pk] = {user[1]: user[0] for user in zk_device_users(device)}
        except Exception:
            logger.error("Could not read the users of %s", device.name, exc_info=True)
    return held


def apply(devices, links, held):
    """
    Link the users the page chose (see ``choices``). Each one is checked again here: the device must be one of the
    columns, the user on it (``held``) and not linked, the employee active and without a user there.

    Returns:
        (how many were linked, how many were left out).
    """
    by_id = {str(device.pk): device for device in devices}
    active = set(
        Employee.objects.filter(
            pk__in={link[1] for link in links if link}, is_active=True
        ).values_list("pk", flat=True)
    )
    taken, busy = defaultdict(set), defaultdict(set)
    for device, user_id, employee in BiometricEmployees.objects.filter(
        device_id__in=list(held)
    ).values_list("device_id_id", "user_id", "employee_id_id"):
        taken[device].add(user_id)
        busy[device].add(employee)
    fresh, left = [], 0
    for link in links:
        device = by_id.get(link[0]) if link else None
        if (
            device is None
            or link[1] not in active
            or link[2] not in held.get(device.pk, {})
            or link[2] in taken[device.pk]
            or link[1] in busy[device.pk]  # an employee has one user on a device
        ):
            left += 1
            continue
        _device, employee, user_id = link
        taken[device.pk].add(user_id)
        busy[device.pk].add(employee)
        fresh.append(
            BiometricEmployees(
                uid=held[device.pk][user_id],
                user_id=user_id,
                employee_id_id=employee,
                device_id=device,
            )
        )
    BiometricEmployees.objects.bulk_create(fresh)
    return len(fresh), left


def hold(devices):
    """Lock the devices until the transaction ends, so that two people do not link the same user."""
    list(
        BiometricDevices._base_manager.select_for_update()
        .filter(pk__in=[device.pk for device in devices])
        .order_by("pk")
        .values_list("pk")
    )


def save(devices, links, unlinks, may_unlink):
    """
    Save what the page chose: the links let go of first, so that a user can move from one employee to another.
    A device with a user to link that cannot be read keeps the links it has.

    Returns:
        (how many were linked, how many were unlinked, how many links were left out).
    """
    held = users_held(devices, links)
    unread = {link[0] for link in links if link} - {str(pk) for pk in held}
    open_to = [d for d in devices if str(d.pk) not in unread and may_unlink(d)]
    with transaction.atomic():
        hold(devices)
        unlinked = release(open_to, unlinks)
        linked, left = apply(devices, links, held)
    return linked, unlinked, left
