/* PDChart.draw — the ONE way a page draws or redraws a Chart.js chart.

   The owner (2026-12-08): "every time it refreshes the bars 0 to 100
   animation play". Every chart on the site was redrawn by destroying it and
   making a new one, and a new Chart.js chart always grows its bars from
   zero. On a page that refreshes itself (the Pipeline overview, every 3 s)
   that meant the "UPLOADS — LAST 30 DAYS" bars re-grew from nothing all day.

   draw() makes the chart the first time (that first grow is fine: it says
   "this just loaded"). Every later call with the same canvas and the same
   kind of chart updates the chart IN PLACE: the datasets keep their
   identity, so Chart.js moves each bar from where it is to its new height —
   an unchanged number does not move at all.

   Usage, instead of `if (c) c.destroy(); c = new Chart(canvas, config);`:
       c = PDChart.draw(c, canvas, config);
   Load after Chart.js. Changing the kind of chart (bar to line) or the
   canvas still makes a fresh one, because Chart.js cannot morph those. */
(function () {
  'use strict';

  function sameShape(chart, canvas, config) {
    if (!chart || chart.canvas !== canvas) return false;
    if ((chart.config.type || '') !== (config.type || '')) return false;
    var a = chart.data.datasets || [], b = (config.data && config.data.datasets) || [];
    if (a.length !== b.length) return false;
    for (var i = 0; i < a.length; i++) {
      if ((a[i].type || '') !== (b[i].type || '')) return false;
    }
    return true;
  }

  function draw(chart, canvas, config) {
    if (sameShape(chart, canvas, config)) {
      chart.data.labels = config.data.labels;
      config.data.datasets.forEach(function (ds, i) {
        var keep = chart.data.datasets[i];
        // Drop keys the new dataset no longer has, then copy the new ones
        // over: the OBJECT stays the same, which is what keeps the bars.
        Object.keys(keep).forEach(function (k) {
          if (!(k in ds) && k.charAt(0) !== '_') delete keep[k];
        });
        Object.keys(ds).forEach(function (k) { keep[k] = ds[k]; });
      });
      if (config.options) chart.options = config.options;
      chart.update();
      return chart;
    }
    if (chart) chart.destroy();
    return new window.Chart(canvas, config);
  }

  window.PDChart = Object.freeze({ draw: draw });
})();
