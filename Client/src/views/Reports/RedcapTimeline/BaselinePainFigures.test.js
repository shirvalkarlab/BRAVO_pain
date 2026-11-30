import React from 'react';
import {createRoot} from 'react-dom/client';
import {act} from 'react-dom/test-utils';
import Plotly from 'plotly.js-dist';
import BaselinePainFigures from './BaselinePainFigures';
import {baselinePoints, baselineStatistics, fixedThresholds} from './baselinePainData';

jest.mock('components/MDTypography', () => ({children}) => <div>{children}</div>);
jest.mock('plotly.js-dist', () => ({react: jest.fn(), purge: jest.fn()}));

const baseline = {
  series: {
    pfs_vas: [['2040-01-04T09:01', 20], ['2040-01-02T09:00', 10], ['2039-12-31T09:00', 0]],
    stage1_vas: [['2041-05-10T14:00', 75]],
    pfs_mpq: [1, 2, 2, 3, 4, 35].map((value, i) => [`2040-01-0${i + 1}T10:00`, value]),
    stage1_mpq: [['2041-05-10T15:00', 12]],
  },
  thresholds: {vas: [76.125, 54.375], mpq: [12.6, 9]}, excluded_stage1: 8,
};

test('linear quartiles, inclusive Tukey limits, zero-length whiskers and finite score selection', () => {
  const stats = values => baselineStatistics(values.map(value => ({value})));
  expect(stats([])).toBeNull();
  expect(stats([5])).toEqual({count: 1, lower: 5, q1: 5, median: 5, q3: 5, upper: 5, mean: 5});
  expect(stats([35, 1, 2, 2, 3, 4])).toEqual({count: 6, lower: 1, q1: 2, median: 2.5, q3: 3.75, upper: 4, mean: 47 / 6});
  expect(stats([0, 0, 0, 8])).toMatchObject({q1: 0, median: 0, q3: 2, lower: 0, upper: 2});
  expect(stats([0, 8, 8, 8])).toMatchObject({q1: 6, median: 8, q3: 8, lower: 6, upper: 8});
  expect(stats([2, 3, 4, 5, 8])).toMatchObject({lower: 2, q1: 3, q3: 5, upper: 8});
  expect(baselinePoints([['invalid', 5], ['2040-01-01 09:00', null], ['2040-01-01 10:00', 0]]))
    .toEqual([{time: '2040-01-01 10:00', value: 0, clock: Date.UTC(2040, 0, 1, 10)}]);
  expect(fixedThresholds([null, 0])).toEqual([expect.objectContaining({label: '50% reduction', score: 0})]);
});

let root, host;
beforeEach(() => {
  global.IS_REACT_ACT_ENVIRONMENT = true;
  Plotly.react.mockClear();
  host = document.createElement('div');
  root = createRoot(host);
});
afterEach(() => act(() => root.unmount()));
function showBaseline(data) {
  const component = <BaselinePainFigures baseline={data}/>;
  act(root.render.bind(root, component));
}

test('renders both 2-by-2 figures with independent axes, only supplied PFS guides and external keys', () => {
  showBaseline(baseline);
  const figures = host.querySelectorAll('figure');
  expect(figures).toHaveLength(2);
  expect(figures[0].textContent).toContain('Stage 1 surveys excluded from the baseline · 8');
  const ids = ['PFS pre-implant · Left-leg / low-back VAS', 'Stage 1 · DBS OFF or 0 mA · Overall VAS',
    'PFS pre-implant · Standard MPQ', 'Stage 1 · DBS OFF or 0 mA · Standard MPQ'];
  for (let figure = 0; figure < 2; figure++) {
    const nodes = [...figures[figure].querySelectorAll('[role="img"]')];
    expect(nodes).toHaveLength(4);
    nodes.forEach((node, i) => {
      expect(node.getAttribute('aria-label')).toBe(ids[i] + (figure ? ' · score distribution' : ' · survey timeline'));
      const [, , layout] = Plotly.react.mock.calls.find(([element]) => element === node);
      expect(layout.xaxis.type).toBe(figure ? 'linear' : 'date');
      expect(layout.xaxis.matches).toBeUndefined();
      expect(layout.yaxis.title.text).toBe(i < 2 ? 'Score (0–100)' : 'Score (0–45)');
      expect(layout.shapes.map(shape => shape.y0)).toEqual([baseline.thresholds.vas, [], baseline.thresholds.mpq, []][i]);
      expect(layout.shapes.every(shape => shape.y1 === shape.y0 && shape.layer === 'below')).toBe(true);
      expect(layout.annotations).toBeUndefined();
      const keys = [...node.parentElement.parentElement.querySelectorAll('span[aria-hidden="true"]')]
        .map(swatch => swatch.parentElement.textContent.trim());
      const [thirty, fifty] = i < 2 ? baseline.thresholds.vas : baseline.thresholds.mpq;
      expect(keys).toEqual(i % 2 === 0 ? [`30% reduction · ${thirty}`, `50% reduction · ${fifty}`] : []);
    });
  }
  const timeline = Plotly.react.mock.calls[0][1][0];
  expect(timeline.x).toEqual(['2039-12-31T09:00', '2040-01-02T09:00', null, '2040-01-04T09:01']);
  expect(timeline.y).toEqual([0, 10, null, 20]);
  expect(timeline.connectgaps).toBe(false);
  const [box, dots, mean] = Plotly.react.mock.calls[6][1];
  expect(box).toMatchObject({type: 'box', q1: [2], median: [2.5], q3: [3.75], lowerfence: [1], upperfence: [4]});
  expect(dots.y).toEqual([1, 2, 2, 3, 4, 35]);
  expect(dots.x[1]).not.toBe(dots.x[2]);
  expect(dots.customdata).toEqual(baseline.series.pfs_mpq.map(([time]) => time));
  expect(mean.y).toEqual([47 / 6]);
  expect(figures[1].textContent).toContain('6 surveys · Mean 7.83 · Median 2.5');
  expect(figures[1].textContent).toContain('1 survey · Mean 12 · Median 12');
});

test('omits absent baseline and preserves missing panel and threshold states on partial inputs', () => {
  showBaseline();
  expect(host.textContent).toBe('');
  expect(Plotly.react).not.toHaveBeenCalled();
  showBaseline({series: {pfs_vas: baseline.series.pfs_vas}, excluded_stage1: 0});
  expect(host.querySelectorAll('[role="img"]')).toHaveLength(2);
  expect(host.textContent.match(/No observations available/g)).toHaveLength(6);
  expect(host.textContent.match(/Unavailable/g)).toHaveLength(4);
  expect(host.textContent).toContain('excluded from the baseline · 0');
});
