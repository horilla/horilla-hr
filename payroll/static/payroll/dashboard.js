staticUrl = $("#statiUrl").attr("data-url");

$(document).ready(function () {
    var myDate = new Date();
    var year = myDate.getFullYear();
    var month = ("0" + myDate.getMonth()).slice(-2);
    if (month == "00") {
        month = "12";
        year = year - 1;
    }
    var formattedDate = year + "-" + month;
    var start_index = 0;
    var per_page = 10;
    var initialLoad = true;

    $("#monthYearField").val(formattedDate);
    const themedOptions = ChartTheme.getThemedOptions();
    const { tickColor } = ChartTheme.getColors();

    function isChartEmpty(chartData) {
        if (!chartData) {
            return true;
        }
        for (let i = 0; i < chartData.length; i++) {
            const hasNonZeroValues = chartData[i].data.some((value) => value !== 0);
            if (hasNonZeroValues) {
                return false; // Return false if any non-zero value is found
            }
        }
        return true; // Return true if all values are zero
    }

    function employee_chart(dataSet, labels) {
        $("#employee_canvas_body").html('<canvas id="employeeChart"></canvas>');
        const styledDataSets = dataSet.map((dataset, index) => {
            return {
                ...dataset,
                borderRadius: 25,
                barPercentage: 0.6,
                categoryPercentage: 0.8
            };
        });
        const employeeChart = document
            .getElementById("employeeChart")
            .getContext("2d");

        const employeeChartData = {
            labels: labels,
            datasets: styledDataSets,
        };

        window["employeeChart"] = {};

        // Chart constructor
        var employeePayrollChart = new Chart(employeeChart, {
            type: "bar",
            data: employeeChartData,
            options: {
                scales: {
                    x: {
                        stacked: true,
                        title: {
                            display: true,
                            text: gettext("Name of Employees"),
                            font: {
                                weight: "bold",
                                size: 16,
                            },
                            color: tickColor,
                        },
                        ...themedOptions.scales.x,
                    },
                    y: {
                        stacked: true,
                        title: {
                            display: true,
                            text: gettext("Amount"),
                            font: {
                                weight: "bold",
                                size: 16,
                            },
                            color: tickColor,
                        },
                        ...themedOptions.scales.y,
                    },
                },
                plugins: {
                    ...themedOptions.plugins,
                },
            },
        });

        window["employeePayrollChart"] = employeePayrollChart
        ChartTheme.observe("employeePayrollChart")

        $("#employeeChart").on("click", function (event) {
            var activeBars = employeePayrollChart.getElementsAtEventForMode(
                event,
                "index",
                { intersect: true },
                true
            );

            if (activeBars.length > 0) {
                var clickedBarIndex = activeBars[0].index;
                var clickedLabel = employeeChartData.labels[clickedBarIndex];
                localStorage.removeItem("savedFilters");
                var selectedDate = $("#monthYearField").val();
                const [year, month] = selectedDate.split("-");
                window.location.href =
                    "/payroll/view-payslip?month=" +
                    month +
                    "&year=" +
                    year +
                    "&search=" +
                    clickedLabel;
            }
        });
    }


    var employee_chart_view = (dataSet, labels) => {
        var period = $("#monthYearField").val();

        $.ajax({
            url: "/payroll/dashboard-employee-chart",
            type: "GET",
            dataType: "json",
            headers: {
                "X-Requested-With": "XMLHttpRequest",
            },
            data: {
                period: period,
            },
            success: (response) => {
                dataSet = response.dataset;
                labels = response.labels;
                employees = response.employees;

                $("#select_employee").html("");
                $("#select_employee").append("<option></option>");

                $.each(employees, function (key, item) {
                    $("#select_employee").append(
                        $("<option>", {
                            value: item[0],
                            text: item[1] + " " + item[2],
                        })
                    );
                });

                $.each(dataSet, function (key, item) {
                    item["data"] = item.data.slice(start_index, start_index + per_page);
                });
                var values = Object.values(labels).slice(
                    start_index,
                    start_index + per_page
                );
                if (isChartEmpty(dataSet)) {
                    $("#employee_canvas_body").html(
                        `<div style="height: 310px; display:flex;align-items: center;justify-content: center;" class="">
                        <div style="" class="">
                        <img style="display: block;width: 70px;margin: 10px auto ;" src="${escHtml(staticUrl + "images/ui/no-money.png")
                        }" class="" alt=""/>
                        <h3 style="font-size:16px" class="oh-404__subtitle">${escHtml(response.message)
                        }</h3>
                        </div>
                    </div>`
                    );
                } else {
                    employee_chart(dataSet, values);
                }
            },
            error: (error) => {
                console.log("Error", error);
            },
        });
    };

    function payslip_details() {
        var period = $("#monthYearField").val();
        $.ajax({
            url: "/payroll/dashboard-payslip-details",
            type: "GET",
            dataType: "json",
            headers: {
                "X-Requested-With": "XMLHttpRequest",
            },
            data: {
                period: period,
            },
            success: (response) => {
                $(".payslip-number").html(response.no_of_emp);
                $(".payslip-amount").html(response.total_amount);
            },
            error: (error) => {
                console.log("Error", error);
            },
        });
    }

    function department_chart_view() {
        var period = $("#monthYearField").val();
        function department_chart(dataSet, labels) {
            $("#department_canvas_body").html(
                '<canvas id="departmentChart"></canvas>'
            );

            const departmentChartData = {
                labels: labels,
                datasets: dataSet,
            };

            window["departmentChart"] = {};
            const departmentChart = document.getElementById("departmentChart");

            // chart constructor
            var departmentPayrollChart = new Chart(departmentChart, {
                type: "pie",
                data: departmentChartData,
                options: {
                    plugins: {
                        ...themedOptions.plugins,
                    },
                }
            });
            window["departmentPayrollChart"] = departmentPayrollChart
            ChartTheme.observe("departmentPayrollChart")

            $("#departmentChart").on("click", function (event) {
                var activeBars = departmentPayrollChart.getElementsAtEventForMode(
                    event,
                    "index",
                    { intersect: true },
                    true
                );

                if (activeBars.length > 0) {
                    var clickedBarIndex = activeBars[0].index;
                    var clickedLabel = departmentChartData.labels[clickedBarIndex];
                    window.location.href = `/payroll/view-payslip?start_date=${$(
                        "#monthYearField"
                    ).val()}-01&department=${clickedLabel}`;
                }
            });
        }

        $.ajax({
            url: "/payroll/dashboard-department-chart",
            type: "GET",
            dataType: "json",
            headers: {
                "X-Requested-With": "XMLHttpRequest",
            },
            data: {
                period: period,
            },
            success: (response) => {
                dataSet = response.dataset;
                labels = response.labels;
                department_total = response.department_total;
                if (department_total.length != 0) {
                    $("#department_total").html("");
                    $("#department_total").show();
                    $("#department_total_empty").hide();
                    $.each(department_total, function (key, value) {
                        $("#department_total").append(
                            `<li class='m-3 department' style = 'cursor: pointer;''><span class='department_item'>${escHtml(value["department"])}</span>: <span> ${value["amount"].toFixed(2)}</span></li>`
                        );
                    });
                } else {
                    $("#department_total").hide();
                    $("#department_total_empty").show();
                    $("#department_total_empty").html(
                        `<div style="display:flex;align-items: center;justify-content: center; padding-top:50px" class="">
                        <div style="" class="">
                        <img style="display: block;width: 70px;margin: 10px auto ;" src="${escHtml(staticUrl + "images/ui/money.png")
                        }" class="" alt=""/>
                        <h3 style="font-size:16px" class="oh-404__subtitle">${escHtml(response.message)
                        }</h3>
                        </div>
                    </div>`
                    );
                }

                if (isChartEmpty(dataSet)) {
                    $("#department_canvas_body").html(
                        `<div style="height: 310px; display:flex;align-items: center;justify-content: center;" class="">
                        <div style="" class="">
                        <img style="display: block;width: 70px;margin: 10px auto ;" src="${escHtml(staticUrl + "images/ui/no-money.png")
                        }" class="" alt=""/>
                        <h3 style="font-size:16px" class="oh-404__subtitle">${escHtml(response.message)
                        }</h3>
                        </div>
                    </div>`
                    );
                } else {
                    department_chart(dataSet, labels);
                }
            },
            error: (error) => {
                console.log("Error", error);
            },
        });
    }
    //   $.ajax({
    //     url: "/payroll/dashboard-department-chart",
    //     type: "GET",
    //     dataType: "json",
    //     headers: {
    //       "X-Requested-With": "XMLHttpRequest",
    //     },
    //     data: {
    //       period: period,
    //     },
    //     success: (response) => {
    //       dataSet = response.dataset;
    //       labels = response.labels;
    //       department_total = response.department_total;
    //       if (department_total.length != 0) {
    //         $("#department_total").html("");
    //         $("#department_total").show();
    //         $("#department_total_empty").hide();
    //         $.each(department_total, function (key, value) {
    //           $("#department_total").append(
    //             `<li class='m-3 department' style = 'cursor: pointer;''><span class='department_item'>${value["department"]}</span>: <span> ${value["amount"]}</span></li>`
    //           );
    //         });
    //       } else {
    //         $("#department_total").hide();
    //         $("#department_total_empty").show();
    //         $("#department_total_empty").html(
    //           `<div style="display:flex;align-items: center;justify-content: center; padding-top:50px" class="">
    //                       <div style="" class="">
    //                       <img style="display: block;width: 70px;margin: 10px auto ;" src="${
    //                         staticUrl + "images/ui/money.png"
    //                       }" class="" alt=""/>
    //                       <h3 style="font-size:16px" class="oh-404__subtitle">${
    //                         response.message
    //                       }</h3>
    //                       </div>
    //                   </div>`
    //         );
    //       }

    //       if (isChartEmpty(dataSet)) {
    //         $("#department_canvas_body").html(
    //           `<div style="height: 310px; display:flex;align-items: center;justify-content: center;" class="">
    //                       <div style="" class="">
    //                       <img style="display: block;width: 70px;margin: 10px auto ;" src="${
    //                         staticUrl + "images/ui/no-money.png"
    //                       }" class="" alt=""/>
    //                       <h3 style="font-size:16px" class="oh-404__subtitle">${
    //                         response.message
    //                       }</h3>
    //                       </div>
    //                   </div>`
    //         );
    //       } else {
    //         department_chart(dataSet, labels);
    //       }
    //     },
    //     error: (error) => {
    //       console.log("Error", error);
    //     },
    //   });




    // function contract_ending(initialLoad) {
    //   var period = $("#monthYearField").val();
    //   var date = period.split("-");
    //   var year = date[0];
    //   var month = parseInt(date[1]);

    //   var monthNames = [
    //     "January",
    //     "February",
    //     "March",
    //     "April",
    //     "May",
    //     "June",
    //     "July",
    //     "August",
    //     "September",
    //     "October",
    //     "November",
    //     "December",
    //   ];
    //   if (initialLoad) {
    //     let date = new Date();
    //     let year = date.getFullYear();
    //     let month = date.getMonth();
    //     var formattedDate = `${monthNames[month]} ${year}`;
    //   } else {
    //     var formattedDate = `${monthNames[month - 1]} ${year}`;
    //   }

    //   $.ajax({
    //     url: "/payroll/dashboard-contract-ending",
    //     type: "GET",
    //     dataType: "json",
    //     headers: {
    //       "X-Requested-With": "XMLHttpRequest",
    //     },
    //     data: {
    //       period: period,
    //       initialLoad: initialLoad,
    //     },
    //     success: (response) => {
    //       var contract_end = response.contract_end;
    //       if (contract_end.length != 0) {
    //         $("#contract_ending").html("");
    //         $.each(contract_end, function (key, value) {
    //           id = value.contract_id;
    //           elem = `<li class='m-3 contract_id' style = "cursor: pointer;" data-id=${id}> ${value.contract_name} </li>`;

    //           $("#contract_ending").append(elem);
    //         });
    //         $(".contract-number").html(
    //           `${formattedDate} : ${contract_end.length}`
    //         );
    //       } else {
    //         $(".contract-number").html(
    //           `${formattedDate} : ${contract_end.length}`
    //         );
    //         $("#contract_ending").html(
    //           `<div style="display:flex;align-items: center;justify-content: center; padding-top:50px" class="">
    //             <div style="" class="">
    //               <img style="display: block;width: 70px;margin: 10px auto ;" src="${
    //                 staticUrl + "images/ui/contract.png"
    //               }" class="" alt=""/>
    //               <h3 style="font-size:16px" class="oh-404__subtitle">${
    //                 response.message
    //               }</h3>
    //             </div>
    //           </div>`
    //         );
    //       }
    //     },
    //     error: (error) => {
    //       console.log("Error", error);
    //     },
    //   });
    // }

    function contract_ending() {

        var period = $("#monthYearField").val();
        var date = period.split("-");
        var year = date[0];
        var month = parseInt(date[1]);


        var currentDate = new Date();
        var currentYear = currentDate.getFullYear();
        var currentMonth = currentDate.getMonth() + 1;
        var inputMonthYear = year * 100 + month;
        var currentMonthYear = currentYear * 100 + currentMonth

        if (inputMonthYear < currentMonthYear) {
            month = currentMonth;
            year = currentYear;
        }
        var monthNames = [
            "January", "February", "March", "April", "May", "June",
            "July", "August", "September", "October", "November", "December"
        ];
        var formattedDate = `${monthNames[month - 1]} ${year}`;

        $(".contract-number").html(
            `${formattedDate} : `
        );

    }

    function contract_expired() {

        var period = $("#monthYearField").val();
        var date = period.split("-");
        var year = date[0];
        var month = parseInt(date[1]);


        var currentDate = new Date();
        var currentYear = currentDate.getFullYear();
        var currentMonth = currentDate.getMonth() + 1;
        var inputMonthYear = year * 100 + month;
        var currentMonthYear = currentYear * 100 + currentMonth

        if (inputMonthYear >= currentMonthYear) {
            if (currentMonth === 1) {
                month = 12;
                year = currentYear - 1;
            } else {
                month = currentMonth - 1;
                year = currentYear;
            }
        }
        var monthNames = [
            "January", "February", "March", "April", "May", "June",
            "July", "August", "September", "October", "November", "December"
        ];
        var formattedDate = `${monthNames[month - 1]} ${year}`;

        $(".contract-expired-number").html(
            `${formattedDate} : `
        );

    }

    employee_chart_view();
    payslip_details();
    department_chart_view();
    contract_ending();
    contract_expired();
    $("#monthYearField").on("change", function () {
        employee_chart_view();
        payslip_details();
        department_chart_view();
        contract_ending();
        contract_expired();
    });

    $("#payroll-employee-next").on("click", function () {
        var period = $("#monthYearField").val();
        $.ajax({
            url: "/payroll/dashboard-employee-chart",
            type: "GET",
            dataType: "json",
            headers: {
                "X-Requested-With": "XMLHttpRequest",
            },
            data: {
                period: period,
            },
            success: (response) => {
                dataSet = response.dataset;
                labels = response.labels;

                updated_data = dataSet;
                if (start_index == 0) {
                    start_index += per_page;
                }
                $.each(updated_data, function (key, item) {
                    item["data"] = item.data.slice(start_index, start_index + per_page);
                });

                var values = Object.values(labels).slice(
                    start_index,
                    start_index + per_page
                );
                if (values.length > 0) {
                    employee_chart(updated_data, values);
                    start_index += per_page;
                }
            },
            error: (error) => {
                console.log("Error", error);
            },
        });
    });

    $("#employee-previous").on("click", function () {
        var period = $("#monthYearField").val();
        $.ajax({
            url: "/payroll/dashboard-employee-chart",
            type: "GET",
            dataType: "json",
            headers: {
                "X-Requested-With": "XMLHttpRequest",
            },
            data: {
                period: period,
            },
            success: (response) => {
                dataSet = response.dataset;
                labels = response.labels;

                if (start_index <= 0) {
                    return;
                }
                start_index -= per_page;
                if (start_index > 0) {
                    updated_data = dataSet.map((item) => ({
                        ...item,
                        data: item.data.slice(start_index - per_page, start_index),
                    }));
                    var values = Object.values(labels).slice(
                        start_index - per_page,
                        start_index
                    );
                    employee_chart(updated_data, values);
                }
            },
            error: (error) => {
                console.log("Error", error);
            },
        });
    });

    $(".filter").on("click", function () {
        $("#back_button").removeClass("d-none");
    });

    $("#contract_ending").on("click", ".contract_id", function () {
        id = $(this).data("id");
        $.ajax({
            url: "/payroll/single-contract-view/" + id,
            type: "GET",
            dataType: "html",
            headers: {
                "X-Requested-With": "XMLHttpRequest",
            },
            data: {
                dashboard: "dashboard",
            },
            success: (response) => {
                $("#ContractModal").toggleClass("oh-modal--show");
                $("#contract_target").html(response);
            },
            error: (error) => {
                console.log("Error", error);
            },
        });
    });

    $("#ContractModal").on("click", ".oh-modal__close", function () {
        $("#ContractModal").removeClass("oh-modal--show");
    });

    $("#department_total").on("click", ".department", function () {
        department = $(this).children(".department_item").text();
        window.location.href = `/payroll/view-payslip?start_date=${$(
            "#monthYearField"
        ).val()}-01&department=${department}`;
    });
});
