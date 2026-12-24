// Escape a value before it is placed in a string of HTML:
//   el.innerHTML = `<b>${escHtml(person.name)}</b>`;
// Works for text and for quoted attribute values. Load this before every script that builds HTML.
window.escHtml = function (value) {
    if (value === null || value === undefined) return "";
    return String(value).replace(/[&<>"'`]/g, function (character) {
        return {
            "&": "&amp;",
            "<": "&lt;",
            ">": "&gt;",
            '"': "&quot;",
            "'": "&#39;",
            "`": "&#96;",
        }[character];
    });
};

// ApexCharts writes legend entries and tooltip titles as HTML. These are its global defaults, so
// every chart shows a category or series name as text. A chart that sets its own formatter or
// custom tooltip has to call escHtml itself.
(function () {
    function text(value) {
        return escHtml(Array.isArray(value) ? value.join(" ") : value);
    }
    window.Apex = Object.assign({}, window.Apex, {
        legend: { formatter: text },
        tooltip: {
            x: {
                formatter: function (value, options) {
                    // The label as the chart itself would print it, then escaped.
                    const globals = options && options.w && options.w.globals;
                    const label = !globals
                        ? null
                        : globals.isBarHorizontal
                          ? globals.yLabelFormatters[0]
                          : globals.xLabelFormatter;
                    return text(label ? label(value, options) : value);
                },
            },
            y: {
                title: {
                    formatter: function (name) {
                        return name ? text(name) + ": " : "";
                    },
                },
            },
        },
    });
})();
