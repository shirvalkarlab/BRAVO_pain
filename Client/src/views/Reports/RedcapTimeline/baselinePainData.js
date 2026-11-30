const GAP_MS = 48 * 60 * 60 * 1000;
const scoreFormat = new Intl.NumberFormat('en-US', {maximumFractionDigits: 2});
export const formatScore = value => scoreFormat.format(value);

export const BASELINE_ROWS = [
  {metric: 'vas', max: 100, step: 20, labels: ['Left-leg / low-back VAS', 'Overall VAS']},
  {metric: 'mpq', max: 45, step: 15, labels: ['Standard MPQ', 'Standard MPQ']},
];
export const BASELINE_PERIODS = [
  {key: 'pfs', label: 'PFS pre-implant', color: '#265d83'},
  {key: 'stage1', label: 'Stage 1 · DBS OFF or 0 mA', color: '#765188'},
];

const thresholdStyles = [
  {label: '30% reduction', color: '#a74c18', dash: 'dash', border: 'dashed'},
  {label: '50% reduction', color: '#227264', dash: 'dot', border: 'dotted'},
];

export function fixedThresholds(scores = []) {
  return thresholdStyles.flatMap((style, index) =>
    Number.isFinite(scores[index]) ? [{...style, score: scores[index]}] : []);
}

export function baselinePoints(rows = []) {
  // Compare the source's offset-free local times on one clock in every browser.
  return rows.flatMap(([time, value]) => {
    const clock = Date.parse(time.replace(' ', 'T') + 'Z');
    return Number.isFinite(value) && Number.isFinite(clock) ? [{time, value, clock}] : [];
  }).sort((a, b) => a.clock - b.clock);
}

export function baselineStatistics(points) {
  if (!points.length) return null;
  const values = points.map(point => point.value).sort((a, b) => a - b);
  const quantile = fraction => {
    const at = (values.length - 1) * fraction;
    const low = values[Math.floor(at)];
    return low + (values[Math.ceil(at)] - low) * (at - Math.floor(at));
  };
  const q1 = quantile(0.25), median = quantile(0.5), q3 = quantile(0.75);
  const reach = 1.5 * (q3 - q1);
  const inliers = values.filter(value => value >= q1 - reach && value <= q3 + reach);
  // When an interpolated quartile lies beyond every inlier, its whisker has zero length.
  return {q1, median, q3, lower: Math.min(q1, inliers[0]), upper: Math.max(q3, inliers.at(-1)),
    mean: values.reduce((sum, value) => sum + value, 0) / values.length, count: values.length};
}

function timeTrace(points, color) {
  const x = [], y = [];
  points.forEach(({time, clock, value}, index) => {
    if (index > 0 && clock - points[index - 1].clock > GAP_MS) {
      x.push(null);
      y.push(null);
    }
    x.push(time);
    y.push(value);
  });
  return {type: 'scatter', name: 'Survey', mode: 'lines+markers', x, y, connectgaps: false,
    line: {color, width: 1}, marker: {color, size: 6},
    hovertemplate: '%{x|%b %d, %Y · %H:%M} Pacific<br>Score %{y}<extra></extra>'};
}

function distributionTraces(points, stats, color) {
  const {q1, median, q3, lower, upper, mean} = stats;
  // Spread tied survey scores side by side while keeping every observed y coordinate exact.
  const counts = new Map(), used = new Map();
  points.forEach(({value}) => counts.set(value, (counts.get(value) || 0) + 1));
  const positions = points.map(({value}) => {
    const index = used.get(value) || 0;
    used.set(value, index + 1);
    const count = counts.get(value);
    return 0.48 + (index - (count - 1) / 2) * Math.min(0.055, 0.6 / count);
  });
  return [
    {type: 'box', name: 'Distribution', orientation: 'v', x: [-0.3], width: 0.54, q1: [q1],
      median: [median], q3: [q3], lowerfence: [lower], upperfence: [upper], boxmean: false,
      line: {color, width: 2}, fillcolor: '#eaf0f5', boxpoints: false, hoverinfo: 'skip'},
    {type: 'scatter', name: 'Survey', mode: 'markers', x: positions, y: points.map(point => point.value),
      customdata: points.map(point => point.time), marker: {color, size: 6, opacity: 0.75},
      hovertemplate: '%{customdata} Pacific<br>Score %{y}<extra></extra>'},
    {type: 'scatter', name: 'Mean', mode: 'markers', x: [-0.3], y: [mean],
      marker: {color: '#172b4d', symbol: 'diamond-open', size: 10, line: {width: 2}},
      hovertemplate: 'Mean %{y:.2f}<extra></extra>'},
  ];
}

export function baselinePanelPlot({points, stats, thresholds, row, period, distribution}) {
  const xaxis = distribution
    ? {type: 'linear', range: [-0.9, 0.95], tickvals: [-0.3, 0.48], ticktext: ['Box', 'Surveys'], fixedrange: true}
    : {type: 'date', nticks: 4, tickformat: '%b %d\n%Y', title: {text: 'Survey date · Pacific time', font: {size: 14}}};
  const shapes = thresholds.map(({score, color, dash}) => ({
    type: 'line', xref: 'paper', x0: 0, x1: 1, yref: 'y', y0: score, y1: score,
    layer: 'below', line: {color, dash, width: 1.6},
  }));
  const traces = distribution ? distributionTraces(points, stats, period.color) : [timeTrace(points, period.color)];
  return {traces, layout: {height: 275, margin: {l: 52, r: 14, t: 12, b: distribution ? 42 : 64},
    xaxis: {...xaxis, automargin: true, showgrid: false, zeroline: false, tickfont: {size: 12}},
    yaxis: {range: [-row.max * 0.03, row.max * 1.03], tick0: 0, dtick: row.step,
      title: {text: `Score (0–${row.max})`, font: {size: 14}}, gridcolor: '#e6ebf0', zeroline: false,
      tickfont: {size: 12}, automargin: true}, shapes}};
}
