import {useMemo} from 'react';
import {Box, Card, Stack} from '@mui/material';
import MDTypography from 'components/MDTypography';
import ComparisonChart from './ComparisonChart';
import {BASELINE_PERIODS, BASELINE_ROWS, baselinePanelPlot, baselinePoints,
  baselineStatistics, fixedThresholds, formatScore} from './baselinePainData';

function Panel({row, period, label, points, stats, thresholds, distribution}) {
  const plot = useMemo(() => points.length ? baselinePanelPlot({
    points, stats, thresholds, row, period, distribution,
  }) : null, [points, stats, thresholds, row, period, distribution]);
  return <Box sx={{minWidth: 0, px: 1}}>
    <MDTypography variant="h6">{period.label}</MDTypography>
    <MDTypography variant="body2">{label} (0–{row.max})</MDTypography>
    {plot ? <>
      <ComparisonChart plot={plot} label={`${period.label} · ${label} · ${distribution ? 'score distribution' : 'survey timeline'}`}/>
      <MDTypography variant="body2">
        {stats.count} {stats.count === 1 ? 'survey' : 'surveys'}
        {distribution && ` · Mean ${formatScore(stats.mean)} · Median ${formatScore(stats.median)}`}
      </MDTypography>
    </> : <MDTypography variant="body2" sx={{py: 2}}>No observations available.</MDTypography>}
    {period.key === 'pfs' && <Box sx={{mt: 1}}><ThresholdKey thresholds={thresholds}/></Box>}
  </Box>;
}

function ThresholdKey({thresholds}) {
  return <Stack direction="row" alignItems="center" gap="4px 18px" flexWrap="wrap" sx={{fontSize: 14}}>
    <strong>Fixed PFS reference scores</strong>
    {thresholds.length ? thresholds.map(({label, color, border, score}) =>
      <span key={label}><span aria-hidden="true" style={{display: 'inline-block', width: 22,
        verticalAlign: 'middle', marginRight: 6, borderTop: `2px ${border} ${color}`}}/>
        {label} · {score}</span>) : <span>Unavailable</span>}
  </Stack>;
}

const NO_THRESHOLDS = [];
const figures = [
  {title: 'Historical baseline · survey timelines', distribution: false,
    caption: 'Dots mark individual surveys. Lines connect surveys recorded up to 48 hours apart. Each panel shows its own date range.'},
  {title: 'Historical baseline · score distributions', distribution: true,
    caption: 'Each dot is a survey, including outliers. Boxes span the 25th to 75th percentiles. The center line marks the median and the open diamond marks the mean. Whiskers extend to the most extreme observed scores within 1.5 interquartile ranges of the box.'},
];

export default function BaselinePainFigures({baseline}) {
  const rows = useMemo(() => BASELINE_ROWS.map(row => ({
    row, thresholds: fixedThresholds(baseline?.thresholds?.[row.metric]),
    panels: BASELINE_PERIODS.map((period, index) => {
      const points = baselinePoints(baseline?.series?.[`${period.key}_${row.metric}`]);
      return {period, label: row.labels[index], points, stats: baselineStatistics(points)};
    }),
  })), [baseline]);
  if (!baseline) return null;
  return <>{figures.map(({title, caption, distribution}) =>
    <Card key={title} component="figure" aria-label={title} sx={{m: 0, minWidth: 0, p: {xs: 1.5, md: 3}}}>
      <Stack spacing={2}>
        <Box component="figcaption">
          <MDTypography variant="h5">{title}</MDTypography>
          <MDTypography variant="body2">{caption}</MDTypography>
          {!distribution && <MDTypography variant="body2">Stage 1 surveys excluded from the baseline · {baseline.excluded_stage1}</MDTypography>}
        </Box>
        {rows.map(({row, thresholds, panels}) =>
          <Box key={row.metric} sx={{borderTop: '1px solid #dce3eb', pt: 1.5}}>
            <Box sx={{display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 310px), 1fr))', gap: 2}}>
              {panels.map(panel => <Panel key={panel.period.key} {...panel} row={row}
                thresholds={panel.period.key === 'pfs' ? thresholds : NO_THRESHOLDS} distribution={distribution}/>)}
            </Box>
          </Box>)}
      </Stack>
    </Card>)}</>;
}
