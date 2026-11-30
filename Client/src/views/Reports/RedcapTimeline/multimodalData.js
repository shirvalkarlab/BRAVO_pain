import {escapeText, filterPoints, metricTraces, transitionLayout} from './data';
import {homeNeuralLayout} from './homeNeuralChartData';
import {dailySeries, fivePointMedian, ouraPoints} from './ouraData';

export const SUMMARY_COLORS = ['#356E9B', '#B86C2D'];
export const SUMMARY_METRICS = ['left_leg_vas_intensity', 'mpq_standard_0_45'];
const SUMMARY_CHOICES = [['left_leg_vas_intensity','vas_intensity','nrs_intensity'], ['mpq_standard_0_45']];
const KNOWN_RANGES = {left_leg_vas_intensity:[0,100],vas_intensity:[0,100],nrs_intensity:[0,10],mpq_standard_0_45:[0,45]};
// Keep the requested standard MPQ measure explicit, including when unavailable.
// Never substitute the distinct legacy sum or relabel overall VAS as left-leg VAS.
export function summarySurveyMetrics(metrics) {
  return SUMMARY_CHOICES.map(keys => {
    const choices = keys.map(key => metrics.find(metric => metric.key === key)).filter(Boolean);
    const metric = choices.find(item => item.points.some(point => Number.isFinite(point.value))) || choices[0];
    return metric ? {...metric, range: metric.range || KNOWN_RANGES[metric.key]} : null;
  });
}
export const SUMMARY_OURA = ['steps', 'sleep_total'];
const dayStamp = day => Date.parse(`${day.slice(0, 10)}T12:00:00Z`);

// Survey dates without observations remain visibly empty. This is a display
// break only; the centered five-observation estimate still uses reviewed points.
export function surveyGapTrace(trace) {
  const x = [], y = [], customdata = [];
  trace.x.forEach((stamp, i) => {
    if (i && dayStamp(stamp) - dayStamp(trace.x[i - 1]) > 86400000) {
      x.push(null); y.push(null); customdata.push(null);
    }
    x.push(stamp); y.push(trace.y[i]); customdata.push(trace.customdata[i]);
  });
  return {...trace, x, y, customdata, connectgaps: false};
}

export function summarySurveyTraces(metrics, visits, phases, range, smooth, homes, unknown) {
  return summarySurveyMetrics(metrics).flatMap((metric, index) => {
    if (!metric) return [];
    return metricTraces(metric, phases, range, smooth, visits[metric.key] || [], homes, true, unknown).map(original => {
      const trend = original.mode === 'lines';
      const trace = trend ? surveyGapTrace(original) : original;
      return {...trace, name: `${metric.label} · ${trend ? '5-point median' : original.name}`,
        yaxis: index ? 'y2' : 'y', showlegend: false,
        line: {...trace.line, color: SUMMARY_COLORS[index]},
        marker: {...trace.marker, color: SUMMARY_COLORS[index]}, connectgaps: false};
    });
  });
}

export function summaryOuraTraces(metrics, range, smooth, visitDays) {
  const days = new Set(visitDays);
  return SUMMARY_OURA.flatMap((key, index) => {
    const metric = metrics.find(item => item.key === key);
    if (!metric) return [];
    const eligible = metric.points.filter(point => Number.isFinite(point.value));
    const make = (points, trend) => {
      const series = dailySeries(ouraPoints(points, range));
      return {type: 'scatter', mode: trend ? 'lines' : 'markers', name: `${metric.label}${trend ? ' · 5-point median' : ''}`,
        x: series.map(point => `${point.day} 12:00:00`), y: series.map(point => point.value), yaxis: index ? 'y2' : 'y',
        showlegend: false, connectgaps: false, line: {color: SUMMARY_COLORS[index], width: 2.5},
        marker: {color: SUMMARY_COLORS[index], size: series.map(point => days.has(point.day) ? 10 : 6), symbol: series.map(point => days.has(point.day) ? 'x' : 'circle')},
        customdata: series.map(point => `${point.day} · Oura day${days.has(point.day) ? '<br>Stimulation-visit day; daily summary may span settings changes.' : ''}${trend ? '<br>Centered median of up to five observed daily values.' : ''}`),
        hovertemplate: `<b>${escapeText(metric.label)}: %{y:.2f} ${escapeText(metric.unit)}</b><br>%{customdata}<extra></extra>`};
    };
    return [make(eligible, false), ...(smooth ? [make(fivePointMedian(eligible), true)] : [])];
  });
}

export function summaryEvents(transitions, range) {
  return filterPoints(transitions, range.start, range.end).map((event, index) => ({...event, number: index + 1}));
}

export function painReferences(baseline, metrics) {
  if (!baseline) return [];
  return SUMMARY_METRICS.flatMap((key, axis) => {
    if (metrics[axis]?.key !== key) return [];
    const name = axis === 0 ? 'VAS' : 'MPQ';
    return baseline.thresholds[name.toLowerCase()].map((score, index) => ({
      name, axis, score, reduction: [30, 50][index],
    }));
  });
}

export function summaryLayout({range, xRange, width, left, right, limits, events, neuralPeriod, references = []}) {
  const compact = width > 0 && width < 600;
  const context = transitionLayout(events);
  // Number-only anchors stay readable on narrow screens. Full existing concise
  // setting/timing context remains on hover and in the shared selector.
  context.annotations = context.annotations.map(annotation => ({...annotation,
    text: String(events.find(event => event.id === annotation.name).number), y: 1.03, yanchor: 'bottom', xanchor: 'center'}));
  for (const {name, axis, score, reduction} of references) {
    const top = reduction === 30;
    context.shapes.push({type:'line', xref:'paper', x0:0, x1:1, yref:axis === 0 ? 'y' : 'y2',
      y0:score, y1:score, layer:'below', line:{color:SUMMARY_COLORS[axis], width:1.5, dash:top ? 'dash' : 'dot'}});
    context.annotations.push({text:`${name} −${reduction}% · ${score.toFixed(1)}`, showarrow:false, captureevents:false,
      xref:'paper', x:axis, xanchor:axis === 0 ? 'left' : 'right', yref:'paper', y:top ? 1 : 0,
      yanchor:top ? 'bottom' : 'top', yshift:top ? 35 : -62, font:{color:SUMMARY_COLORS[axis],size:compact ? 11 : 14}});
  }
  const extra = references.length > 0;
  return {autosize: true, height: (compact ? 370 : 410) + (extra ? 70 : 0),
    margin: {l: compact ? 56 : 80, r: compact ? 58 : 80, t: extra ? 73 : 35, b: extra ? 97 : 65},
    paper_bgcolor: 'transparent', plot_bgcolor: 'transparent', font: {family: 'Roboto, sans-serif', color: '#344767', size: compact ? 12 : 14},
    xaxis: {type: 'date', range: xRange || [`${range.start} 00:00:00`, `${range.end} 23:59:59`],
      title: {text: 'Date · Pacific time', standoff: 12}, nticks: compact ? 3 : 7, automargin: true, showgrid: false},
    yaxis: {title: {text: left, standoff: 8}, ...(limits?.[0] ? {range: limits[0]} : {rangemode: 'tozero'}),
      color: SUMMARY_COLORS[0], automargin: true, zeroline: false, gridcolor: '#edf0f4'},
    yaxis2: {title: {text: right, standoff: 8}, ...(limits?.[1] ? {range: limits[1]} : {rangemode: 'tozero'}),
      color: SUMMARY_COLORS[1], overlaying: 'y', side: 'right', automargin: true, zeroline: false, showgrid: false},
    ...(neuralPeriod ? (() => {const neural = homeNeuralLayout(neuralPeriod,width); return {yaxis:{...neural.yaxis,title:{...neural.yaxis.title,text:left}},yaxis2:{...neural.yaxis2,title:{...neural.yaxis2.title,text:right}}};})() : {}),
    shapes: context.shapes, annotations: context.annotations, showlegend: false, hovermode: 'closest',
    hoverlabel: {align: 'left'}, uirevision: `${range.start}:${range.end}`};
}

export function relayoutRange(event) {
  if (event['xaxis.autorange']) return null;
  if (event['xaxis.range']) return event['xaxis.range'];
  if (event['xaxis.range[0]'] !== undefined && event['xaxis.range[1]'] !== undefined) return [event['xaxis.range[0]'], event['xaxis.range[1]']];
  return undefined;
}
export function hoverTime(value) {
  return typeof value === 'number' ? new Date(value).toISOString().replace('T', ' ').slice(0, 23) : value;
}
