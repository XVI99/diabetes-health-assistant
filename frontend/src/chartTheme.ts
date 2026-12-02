export const chartTheme = {
  color: ['#328a70', '#7cae9a', '#6c92a0', '#c2aa77', '#8b9eae', '#b8cdbb'],
  textStyle: {
    fontFamily: 'Segoe UI, Microsoft YaHei, sans-serif',
    color: '#82928a',
    fontSize: 11,
  },
  backgroundColor: 'transparent',
  grid: { left: 22, right: 25, top: 38, bottom: 25, containLabel: true },
  legend: {
    icon: 'circle',
    itemWidth: 7,
    itemHeight: 7,
    textStyle: { color: '#82928a', fontSize: 11 },
  },
  categoryAxis: {
    axisLine: { lineStyle: { color: '#e5ece8' } },
    axisTick: { show: false },
    axisLabel: { color: '#8d9b93', fontSize: 10 },
    splitLine: { show: false },
  },
  valueAxis: {
    axisLine: { show: false },
    axisTick: { show: false },
    axisLabel: { color: '#8d9b93', fontSize: 10 },
    splitLine: { lineStyle: { color: '#eef2f0', type: 'dashed' } },
  },
  line: { smooth: 0.25, symbol: 'circle', symbolSize: 5, lineStyle: { width: 2.5 } },
  bar: { barMaxWidth: 32, itemStyle: { borderRadius: [4, 4, 0, 0] } },
  pie: { itemStyle: { borderColor: '#fff', borderWidth: 3 } },
  tooltip: {
    backgroundColor: '#fff',
    borderColor: '#e7eeea',
    textStyle: { color: '#526e60', fontSize: 11 },
    extraCssText: 'box-shadow:0 8px 25px #1b3d2410;border-radius:8px;padding:12px',
  },
}
