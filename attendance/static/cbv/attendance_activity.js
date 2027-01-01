if (typeof tickCheckboxes === "function") {
    tickCheckboxes();
}
function makeListUnique(list) {
    return Array.from(new Set(list));
}

if (typeof tickactivityCheckboxes === "function") {
    tickactivityCheckboxes();
}
function makeactivityListUnique(list) {
    return Array.from(new Set(list));
}

if (typeof ticklatecomeCheckboxes === "function") {
    ticklatecomeCheckboxes();
}
function makelatecomeListUnique(list) {
    return Array.from(new Set(list));
}

function getCookie(name) {
    let cookieValue = null;
    if (document.cookie && document.cookie !== "") {
        const cookies = document.cookie.split(";");
        for (let i = 0; i < cookies.length; i++) {
            const cookie = cookies[i].trim();
            // Does this cookie string begin with the name we want?
            if (cookie.substring(0, name.length + 1) === name + "=") {
                cookieValue = decodeURIComponent(cookie.substring(name.length + 1));
                break;
            }
        }
    }
    return cookieValue;
}

// Re-run the activity nav's current search/filter, which swaps a fresh list
// into #listContainer.
function refreshAttendanceActivityList() {
    var apply = document.getElementById("applyFilter");
    if (apply) {
        apply.click();
    } else {
        location.reload();
    }
}

function deleteAttendanceNav() {
    ids = [];
    ids.push($("#selectedInstances").attr("data-ids"));
    ids = JSON.parse($("#selectedInstances").attr("data-ids"));
    if (ids.length === 0) {
        Swal.fire({
            text: i18nMessages.noRowsSelected,
            icon: "warning",
            confirmButtonText: i18nMessages.close,
        });
    } else {
        Swal.fire({
            text: i18nMessages.confirmBulkDelete,
            icon: "error",
            showCancelButton: true,
            confirmButtonColor: "#d33",
            cancelButtonColor: "#6c757d",
            confirmButtonText: i18nMessages.confirm,
            cancelButtonText: i18nMessages.cancel,
        }).then(function (result) {
            if (result.isConfirmed) {
                ids = [];
                ids.push($("#selectedInstances").attr("data-ids"));
                ids = JSON.parse($("#selectedInstances").attr("data-ids"));
                $.ajax({
                    type: "POST",
                    url: "/attendance/attendance-activity-bulk-delete/",
                    data: {
                        csrfmiddlewaretoken: getCookie("csrftoken"),
                        ids: JSON.stringify(ids),
                    },
                    complete: function () {
                        // This is the Check-in / Check-out Log page: reload its own
                        // list. refreshAttendanceListContainer() reloads the
                        // Attendances tab view, which is a different page.
                        refreshAttendanceActivityList();
                    },
                });
            }
        });
    }
}


// Pair the individual punches into attendance activity (the ticked ones, or everything listed), then reload.
// A summary of what it would change is shown first (nothing is written); the computation runs on Confirm.
function computePunchActivity() {
    var ids = JSON.parse($("#selectedInstances").attr("data-ids") || "[]");
    var send = function (extra, done) {
        $.ajax({
            type: "POST",
            url: "/attendance/punch-log-compute-activity/",
            data: Object.assign({ csrfmiddlewaretoken: getCookie("csrftoken"), ids: JSON.stringify(ids) }, extra),
            success: done,
            error: function () { Swal.close(); },
        });
    };
    Swal.fire({ title: "...", allowOutsideClick: false, showConfirmButton: false, didOpen: function () { Swal.showLoading(); } });
    send({ preview: 1 }, function (plan) {
        Swal.fire({
            title: plan.title,
            html: plan.html,
            width: 640,
            showCancelButton: plan.changed,
            confirmButtonText: plan.changed ? plan.confirm : plan.close,
            cancelButtonText: plan.cancel,
            confirmButtonColor: "#008000",
            cancelButtonColor: "#6c757d",
        }).then(function (result) {
            if (!result.isConfirmed || !plan.changed) return;
            Swal.fire({ title: plan.waiting, allowOutsideClick: false, showConfirmButton: false, didOpen: function () { Swal.showLoading(); } });
            send({}, function () {
                Swal.close();
                $("#reloadMessagesButton").click();
                $("#punchLogListContainer .reload-record").first().click();
            });
        });
    });
}

// Delete the individual punches ticked on the Punch Logs tab, then reload that list.
function deletePunchLogNav() {
    var ids = JSON.parse($("#selectedInstances").attr("data-ids") || "[]");
    if (ids.length === 0) {
        Swal.fire({
            text: i18nMessages.noRowsSelected,
            icon: "warning",
            confirmButtonText: i18nMessages.close,
        });
        return;
    }
    Swal.fire({
        text: i18nMessages.confirmBulkDelete,
        icon: "error",
        showCancelButton: true,
        confirmButtonColor: "#d33",
        cancelButtonColor: "#6c757d",
        confirmButtonText: i18nMessages.confirm,
        cancelButtonText: i18nMessages.cancel,
    }).then(function (result) {
        if (!result.isConfirmed) return;
        $.ajax({
            type: "POST",
            url: "/attendance/punch-log-bulk-delete/",
            data: {
                csrfmiddlewaretoken: getCookie("csrftoken"),
                ids: JSON.stringify(ids),
            },
            success: function (script) {
                $("#selectedInstances").attr("data-ids", "[]");
                $("#punchLogListContainer .reload-record").first().click();
            },
        });
    });
}


function importAttendanceNav() {
    Swal.fire({
        text: i18nMessages.downloadTemplate,
        icon: "question",
        showCancelButton: true,
        confirmButtonColor: "#008000",
        cancelButtonColor: "#6c757d",
        confirmButtonText: i18nMessages.confirm,
        cancelButtonText: i18nMessages.cancel,
    }).then(function (result) {
        if (result.isConfirmed) {
            $.ajax({
                type: "GET",
                url: "/attendance/attendance-excel",
                dataType: "binary",
                xhrFields: {
                    responseType: "blob",
                },
                success: function (response) {
                    const file = new Blob([response], {
                        type: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    });
                    const url = URL.createObjectURL(file);
                    const link = document.createElement("a");
                    link.href = url;
                    link.download = "attendance_excel.xlsx";
                    document.body.appendChild(link);
                    link.click();
                },
                error: function (xhr, textStatus, errorThrown) {
                    console.error("Error downloading file:", errorThrown);
                },
            });
        }
    });
}



function importAttendanceActivity() {
    Swal.fire({
        text: i18nMessages.downloadTemplate,
        icon: "question",
        showCancelButton: true,
        confirmButtonColor: "#008000",
        cancelButtonColor: "#6c757d",
        confirmButtonText: i18nMessages.confirm,
        cancelButtonText: i18nMessages.cancel,
    }).then(function (result) {
        if (result.isConfirmed) {
            $.ajax({
                type: "GET",
                url: "/attendance/attendance-activity-import-excel",
                dataType: "binary",
                xhrFields: {
                    responseType: "blob",
                },
                success: function (response) {
                    const file = new Blob([response], {
                        type: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    });
                    const url = URL.createObjectURL(file);
                    const link = document.createElement("a");
                    link.href = url;
                    link.download = "activity_excel.xlsx";
                    document.body.appendChild(link);
                    link.click();
                },
                error: function (xhr, textStatus, errorThrown) {
                    console.error("Error downloading file:", errorThrown);
                },
            });
        }
    });
}


function bulkDeleteAttendanceNav() {
    let ids = [];

    // Collect data-ids from all three elements
    const selectors = [
        "#validateselectedInstances",
        "#overtimeselectedInstances",
        "#validatedselectedInstances"
    ];

    selectors.forEach(function (selector) {
        const element = $(selector);
        if (element.length && element.attr("data-ids")) {
            try {
                const parsedIds = JSON.parse(element.attr("data-ids"));
                if (Array.isArray(parsedIds)) {
                    ids = ids.concat(parsedIds);
                }
            } catch (e) {
                console.error("Invalid JSON in", selector);
            }
        }
    });

    if (ids.length === 0) {
        Swal.fire({
            text: i18nMessages.noRowsSelected,
            icon: "warning",
            confirmButtonText: i18nMessages.close,
        });
        return;
    }

    Swal.fire({
        text: i18nMessages.confirmBulkDelete,
        icon: "error",
        showCancelButton: true,
        confirmButtonColor: "#d33",
        cancelButtonColor: "#6c757d",
        confirmButtonText: i18nMessages.confirm,
        cancelButtonText: i18nMessages.cancel,
    }).then(function (result) {
        if (result.isConfirmed) {
            $.ajax({
                type: "POST",
                url: "/attendance/attendance-bulk-delete/",
                traditional: true,
                data: {
                    csrfmiddlewaretoken: getCookie("csrftoken"),
                    ids: ids,
                },
                complete: function () {
                    refreshAttendanceListContainer();
                },
            });
        }
    });
}


function showApproveAlert(dataReqValue) {
    Swal.fire({
        title: gettext('Pending Attendance Update Request!'),
        text: gettext('An attendance request exists for updating this attendance prior to validation.'),
        icon: 'warning',
        confirmButtonText: gettext('View Request'),
        showCancelButton: true,
        cancelButtonText: i18nMessages.close,
        preConfirm: () => {
            // Redirect to the page based on dataReqValue
            localStorage.setItem("attendanceRequestActiveTab", "#tab_1")
            window.location.href = dataReqValue;

        },
    });
}


function bulkValidateTabAttendance(dataReqValue) {
    ids = [];
    ids.push($("#validateselectedInstances").attr("data-ids"));
    ids = JSON.parse($("#validateselectedInstances").attr("data-ids"));
    if (ids.length === 0) {
        Swal.fire({
            text: i18nMessages.noRowsSelected,
            icon: "warning",
            confirmButtonText: i18nMessages.close,
        });
    } else {
        Swal.fire({
            text: gettext("Do you really want to validate all the selected attendances?"),
            icon: "info",
            showCancelButton: true,
            confirmButtonColor: "#008000",
            cancelButtonColor: "#6c757d",
            confirmButtonText: i18nMessages.confirm,
            cancelButtonText: i18nMessages.cancel,
        }).then(function (result) {
            if (result.isConfirmed) {
                ids = [];
                ids.push($("#validateselectedInstances").attr("data-ids"));
                ids = JSON.parse($("#validateselectedInstances").attr("data-ids"));
                $.ajax({
                    type: "POST",
                    url: "/attendance/validate-bulk-attendance/",
                    data: {
                        csrfmiddlewaretoken: getCookie("csrftoken"),
                        ids: JSON.stringify(ids),
                    },
                    complete: function () {
                        refreshAttendanceListContainer();
                    },
                });
            }
        });
    }
}

function bulkResolveTabAttendance() {
    var ids = JSON.parse($("#validateselectedInstances").attr("data-ids") || "[]");
    if (ids.length === 0) {
        Swal.fire({
            text: i18nMessages.noRowsSelected,
            icon: "warning",
            confirmButtonText: i18nMessages.close,
        });
        return;
    }
    // show the dialog at once with a filling bar, the analysis of a big selection takes a while
    if (!document.getElementById("brzShellStyle")) {
        $("head").append(
            '<style id="brzShellStyle">' +
                "#genericModalBody:has(.brz-shell){max-width:1000px;width:94vw}" +
                ".brz-shell-head{display:flex;align-items:center;gap:.8rem;padding:.9rem 1.3rem;border-bottom:1px solid #eaecf0}" +
                ".brz-shell-ico{width:40px;height:40px;border-radius:12px;display:grid;place-items:center;font-size:21px;color:var(--primary-600,#e54f38);background:color-mix(in srgb,var(--primary-600,#e54f38) 12%,#fff)}" +
                ".brz-shell-h{font-size:1.08rem;font-weight:700;color:#101828;line-height:1.3}" +
                ".brz-shell-s{font-size:.78rem;color:#667085}" +
                ".brz-shell-body{max-width:640px;margin:2rem auto 2.4rem;padding:1.3rem 1.5rem 1.2rem;border:1px solid #eaecf0;border-radius:14px;background:#fff;box-shadow:0 1px 2px rgba(16,24,40,.04)}" +
                ".brz-shell-row{display:flex;align-items:center;justify-content:space-between;gap:1rem;margin-bottom:.8rem}" +
                ".brz-shell-title{font-size:.98rem;font-weight:700;color:#101828}" +
                ".brz-shell-pct{font-size:.95rem;font-weight:700;color:var(--primary-600,#e54f38);background:color-mix(in srgb,var(--primary-600,#e54f38) 10%,#fff);border-radius:999px;padding:.15rem .7rem;font-variant-numeric:tabular-nums}" +
                ".brz-shell-track{position:relative;height:12px;border-radius:999px;background:#f2f4f7;box-shadow:inset 0 1px 2px rgba(16,24,40,.08);overflow:hidden}" +
                ".brz-shell-fill{position:absolute;inset:0 auto 0 0;width:2%;border-radius:999px;background:linear-gradient(90deg,var(--primary-600,#e54f38),color-mix(in srgb,var(--primary-600,#e54f38) 65%,#f79009));transition:width .4s ease}" +
                ".brz-shell-fill::after{content:'';position:absolute;inset:0;background:linear-gradient(90deg,transparent,rgba(255,255,255,.55),transparent);transform:translateX(-100%);animation:brzshell 1.1s linear infinite}" +
                "@keyframes brzshell{to{transform:translateX(100%)}}" +
                ".brz-shell-note{margin-top:.7rem;color:#475467;font-size:.82rem}" +
                "</style>"
        );
    }
    $("#genericModalBody").html(
        '<div class="brz-shell"><div class="brz-shell-head"><div class="brz-shell-ico"><ion-icon name="build-outline"></ion-icon></div><div><div class="brz-shell-h">' +
            gettext("Fix Attendance Problems") +
            '</div><div class="brz-shell-s">' +
            ids.length +
            " " +
            (ids.length === 1 ? gettext("Day Selected") : gettext("Days Selected")) +
            '</div></div></div><div class="brz-shell-body"><div class="brz-shell-row"><span class="brz-shell-title">' +
            gettext("Reading The Punches Of The Selected Days") +
            '</span><span class="brz-shell-pct" id="brzShellPct">0%</span></div><div class="brz-shell-track"><div class="brz-shell-fill" id="brzShellFill"></div></div><div class="brz-shell-note" id="brzShellNote">' +
            gettext("A Large Selection Can Take A Little While.") +
            "</div></div></div>"
    );
    $("#genericModal").addClass("oh-modal--show");
    // the server cannot report how far the reading is, so the bar eases toward 95% at the pace of about 8 ms a day
    var shellStarted = Date.now();
    var shellTotal = Math.max(1.5, ids.length * 0.008 + 1);
    var shellTimer = setInterval(function () {
        var fill = document.getElementById("brzShellFill");
        if (!fill) {
            clearInterval(shellTimer);
            return;
        }
        var seconds = (Date.now() - shellStarted) / 1000;
        var percent = Math.min(95, Math.round(95 * (1 - Math.exp((-3 * seconds) / shellTotal))));
        fill.style.width = Math.max(2, percent) + "%";
        document.getElementById("brzShellPct").textContent = percent + "%";
    }, 250);
    $.ajax({
        type: "POST",
        url: "/attendance/bulk-resolve/",
        data: {
            csrfmiddlewaretoken: getCookie("csrftoken"),
            step: "review",
            ids: JSON.stringify(ids),
        },
        success: function (response) {
            clearInterval(shellTimer);
            $("#genericModalBody").html(response);
            if (window.htmx) {
                htmx.process(document.getElementById("genericModalBody"));
            }
            $("#genericModal").addClass("oh-modal--show");
        },
        error: function () {
            clearInterval(shellTimer);
            $("#genericModal").removeClass("oh-modal--show");
            Swal.fire({ text: gettext("Something went wrong. Please try again."), icon: "error" });
        },
    });
}

function otBulkValidateTabAttendance(dataReqValue) {
    ids = [];
    ids.push($("#overtimeselectedInstances").attr("data-ids"));
    ids = JSON.parse($("#overtimeselectedInstances").attr("data-ids"));
    if (ids.length === 0) {
        Swal.fire({
            text: gettext("No rows are selected from OT Attendances."),
            icon: "warning",
            confirmButtonText: i18nMessages.close,
        });
    } else {
        Swal.fire({
            text: gettext("Do you really want to approve OT for all the selected attendances?"),
            icon: "success",
            showCancelButton: true,
            confirmButtonColor: "#008000",
            cancelButtonColor: "#6c757d",
            confirmButtonText: i18nMessages.confirm,
            cancelButtonText: i18nMessages.cancel,
        }).then(function (result) {
            if (result.isConfirmed) {
                ids = [];
                ids.push($("#overtimeselectedInstances").attr("data-ids"));
                ids = JSON.parse($("#overtimeselectedInstances").attr("data-ids"));

                $.ajax({
                    type: "POST",
                    url: "/attendance/approve-bulk-overtime/",
                    data: {
                        csrfmiddlewaretoken: getCookie("csrftoken"),
                        ids: JSON.stringify(ids),
                    },
                    complete: function () {
                        refreshAttendanceListContainer();
                    },
                });
            }
        });
    }
}

// The tabs open on the last 7 days. A request from the filter form that does not carry the first-load flag is the
// person filtering or clearing the dates, so from then on a refresh must not bring the 7 day default back.
var attendanceDatesChosen = false;
document.addEventListener("htmx:configRequest", function (event) {
    var element = event.detail && event.detail.elt;
    if (element && element.closest && element.closest("#filterForm") && !("default_filter" in event.detail.parameters)) {
        attendanceDatesChosen = true;
    }
});

function attendanceTabReloadUrl() {
    var url = "/attendance/attendances-tab-view/";
    // Each tab now carries its own independent Nav (its own #filterForm),
    // so scope the lookup to the active tab's own subtree - a bare
    // document.getElementById("filterForm") would always resolve to
    // whichever tab's form happens to sit first in the DOM once more than
    // one tab has been visited.
    var activeTab = document.querySelector("#attendances-tab .oh-tabs__content--active");
    var form = (activeTab && activeTab.querySelector("#filterForm")) || document.getElementById("filterForm");
    if (form && typeof jQuery !== "undefined") {
        var params = jQuery(form).serialize();
        // a refresh after an action (validate, bulk resolve, delete) keeps the list on the last 7 days it opened on
        if (params && !attendanceDatesChosen && params.indexOf("default_filter=") === -1) {
            params += "&default_filter=on";
        }
        if (params) {
            url = "/attendance/attendances-tab-view/?" + params;
        }
    }
    return url;
}

function openAttendanceTabAfterInject(container) {
    var scope = container.querySelector("#attendances-tab") || container;
    setTimeout(function () {
        var btn =
            scope.querySelector(".oh-tabs__tab--active") ||
            scope.querySelector(".oh-tabs__tab") ||
            scope.querySelector("button[data-target]");
        if (btn) {
            btn.click();
        }
    }, 120);
}

var _refreshAttendanceContainerTimer = null;

function refreshAttendanceListContainerImmediately() {
    var doneMessages = function () {
        if (typeof jQuery !== "undefined" && $("#reloadMessagesButton").length) {
            $("#reloadMessagesButton").click();
        }
    };
    var listUrl = attendanceTabReloadUrl();
    if (typeof htmx !== "undefined" && typeof htmx.ajax === "function") {
        htmx
            .ajax("GET", listUrl, {
                target: "#listContainer",
                swap: "innerHTML",
                headers: {
                    "HX-Current-URL": window.location.href,
                },
            })
            .then(doneMessages)
            .catch(doneMessages);
        return;
    }
    $.ajax({
        type: "GET",
        url: listUrl,
        headers: {
            "HX-Request": "true",
            "HX-Current-URL": window.location.href,
        },
        success: function (html) {
            var c = document.getElementById("listContainer");
            if (c) {
                c.innerHTML = html;
                if (typeof htmx !== "undefined") {
                    htmx.process(c);
                }
                openAttendanceTabAfterInject(c);
            }
            doneMessages();
        },
    });
}

function refreshAttendanceListContainer() {
    if (_refreshAttendanceContainerTimer) {
        clearTimeout(_refreshAttendanceContainerTimer);
    }
    _refreshAttendanceContainerTimer = setTimeout(function () {
        _refreshAttendanceContainerTimer = null;
        refreshAttendanceListContainerImmediately();
    }, 50);
}

document.addEventListener("reloadAttendanceView", function () {
    refreshAttendanceListContainer();
});

document.addEventListener("showMessages", function () {
    var btn = document.getElementById("reloadMessagesButton");
    if (btn) btn.click();
});

document.body.addEventListener("htmx:afterRequest", function (evt) {
    var d = evt.detail;
    if (!d || !d.xhr || !d.xhr.responseURL) {
        return;
    }
    var url = d.xhr.responseURL;
    if (url.indexOf("/attendance/validate-this-attendance/") !== -1) {
        var btn = document.getElementById("reloadMessagesButton");
        if (btn) btn.click();
        if (d.successful) {
            refreshAttendanceListContainer();
        }
        return;
    }
    if (!d.successful) {
        return;
    }
    if (url.indexOf("/attendance/approve-overtime/") === -1) {
        return;
    }
    refreshAttendanceListContainer();
});

// ---- Fix Requests: answer a request, or many, straight from the list ----------------------------------
function punchFixDialog(o) {
    if (!document.getElementById("pf-swal-style")) {
        var P = ".swal2-container .swal2-popup.prx-swal:not(.swal2-toast)";
        $("<style id='pf-swal-style'>" + P + "{width:28rem;max-width:94vw;padding:1.5rem 1.6rem 1.3rem;border-radius:14px;text-align:left}" +
            P + " .swal2-title{font-size:1.1rem;font-weight:600;color:#101828;padding:0;text-align:left}" +
            P + " .swal2-html-container{font-size:.86rem;color:#667085;margin:.35rem 0 0;text-align:left}" +
            P + " .swal2-input-label{justify-content:flex-start;margin:1rem 0 0;padding:0;font-size:.8rem;font-weight:600;color:#344054}" +
            P + " .swal2-textarea{display:block;box-sizing:border-box;width:100%;min-height:96px;margin:.45rem 0 0;padding:.6rem .75rem;border:1px solid #d0d5dd;border-radius:8px;font-size:.88rem;box-shadow:none}" +
            P + " .swal2-validation-message{margin:.6rem 0 0;background:#fef3f2;color:#b42318;font-size:.78rem;justify-content:flex-start}" +
            P + " .swal2-actions{justify-content:flex-end;margin:1.2rem 0 0;gap:.6rem;width:100%}" +
            P + " .swal2-actions .oh-btn{height:34px;min-height:34px;margin:0;padding:0 1.2rem;font-size:.84rem}</style>").appendTo("head");
    }
    return Swal.fire({
        title: o.title, text: o.text, input: o.label ? "textarea" : undefined, inputLabel: o.label,
        showCancelButton: true, buttonsStyling: false, reverseButtons: true,
        customClass: { popup: "prx-swal", confirmButton: "oh-btn oh-btn--secondary oh-btn--shadow", cancelButton: "oh-btn oh-btn--light" },
        confirmButtonText: o.confirm, cancelButtonText: o.cancel,
        inputValidator: o.required ? function (v) { return v && v.trim() ? null : o.required; } : undefined,
    });
}

function punchFixSend(url, data) {
    $.ajax({
        type: "POST", url: url, data: Object.assign({ csrfmiddlewaretoken: getCookie("csrftoken") }, data),
        success: function (script) {
            $("#selectedInstances").attr("data-ids", "[]");
            $("body").append(script);
        },
    });
}

// The version of a request as the list last showed it, also on another page of the list: one
// changed since is not approved unseen.
var punchFixSeen = {};

function punchFixRemember() {
    document.querySelectorAll("[data-fix-id]").forEach(function (row) {
        punchFixSeen[row.getAttribute("data-fix-id")] = row.getAttribute("data-fix-version");
    });
}

document.addEventListener("htmx:afterSettle", punchFixRemember);

function punchFixVersions(ids) {
    var found = {};
    punchFixRemember();
    ids.forEach(function (id) {
        if (punchFixSeen[id]) found[id] = punchFixSeen[id];
    });
    return found;
}

function punchFixAnswer(id, action) {
    var url = "/attendance/punch-fix-review/" + id + "/";
    if (action === "approve") {
        punchFixDialog({ title: punchFixText.fixApproveTitle, text: punchFixText.fixApproveText, confirm: punchFixText.fixApprove, cancel: i18nMessages.cancel }).then(function (r) {
            if (r.isConfirmed) punchFixSend(url, { action: "approve", version: punchFixVersions([id])[id] || "" });
        });
        return;
    }
    punchFixDialog({ title: punchFixText.fixRejectTitle, label: punchFixText.fixRejectLabel, required: punchFixText.fixNoteNeeded, confirm: punchFixText.fixReject, cancel: i18nMessages.cancel }).then(function (r) {
        if (r.isConfirmed) punchFixSend(url, { action: "reject", note: r.value });
    });
}

function punchFixBulk() {
    var ids = $(".fix-pick").length
        ? $(".fix-pick:checked").map(function () { return this.value; }).get()
        : JSON.parse($("#selectedInstances").attr("data-ids") || "[]");
    if (!ids.length) {
        Swal.fire({ text: i18nMessages.noRowsSelected, icon: "warning", confirmButtonText: i18nMessages.close });
        return;
    }
    punchFixDialog({ title: punchFixText.fixBulkTitle, text: punchFixText.fixBulkText, confirm: punchFixText.fixApprove, cancel: i18nMessages.cancel }).then(function (r) {
        if (r.isConfirmed) punchFixSend("/attendance/punch-fix-bulk/", { ids: JSON.stringify(ids), versions: JSON.stringify(punchFixVersions(ids)) });
    });
}
