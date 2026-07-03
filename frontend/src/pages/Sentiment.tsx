// 市场情绪页 — 情绪周期序列 + 打板赚钱效应
//
// 数据: /api/sentiment/history (多日序列) + /api/sentiment/limit-review (昨日涨停今日表现)
// 与看板的分工: 看板是单日快照, 本页看多日周期 (冰点→修复→高潮→退潮)。
import { useEffect, useMemo, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import * as echarts from 'echarts'
import type { EChartsOption } from 'echarts'
import { Loader2, Thermometer } from 'lucide-react'
import { api, type SentimentDay } from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { PageHeader } from '@/components/PageHeader'
import { EmptyState } from '@/components/EmptyState'
import { StockPreviewDialog } from '@/components/StockPreviewDialog'
import { cn } from '@/lib/cn'
import { useChartTheme, type ChartTheme } from '@/lib/theme'

// 序列颜色 (A股红涨绿跌, 双主题通用); 画布轴/网格/tooltip 主题相关色走 useChartTheme
const C = {
  bull: '#F04438',
  bear: '#12B76A',
  accent: '#3B82F6',
  amber: '#F59E0B',
  gray: '#71717A',
}

const DAY_OPTIONS = [20, 30, 60] as const

function fmtPct(v: number | null | undefined, digits = 1) {
  if (v == null || Number.isNaN(Number(v))) return '--'
  const n = Number(v) * 100
  return `${n >= 0 ? '+' : ''}${n.toFixed(digits)}%`
}

function fmtAmountYi(v: number | null | undefined) {
  if (v == null || Number.isNaN(Number(v))) return '--'
  return `${(Number(v) / 1e8).toFixed(0)} 亿`
}

function pctClass(v: number | null | undefined) {
  if (v == null) return 'text-muted'
  return Number(v) > 0 ? 'text-bull' : Number(v) < 0 ? 'text-bear' : 'text-muted'
}

function emotionColor(score: number) {
  if (score >= 70) return C.bull
  if (score >= 55) return C.amber
  if (score >= 45) return C.gray  // 震荡: 中性灰, 双主题通用
  if (score >= 30) return C.accent
  return C.bear
}

// ── 统计卡片 ────────────────────────────────────────────
function StatTile({ label, value, sub, valueClass }: {
  label: string
  value: React.ReactNode
  sub?: React.ReactNode
  valueClass?: string
}) {
  return (
    <div className="min-w-0 rounded-card border border-border bg-surface/80 px-3 py-2.5">
      <div className="text-[11px] text-muted">{label}</div>
      <div className={cn('mt-1 text-lg font-semibold tabular-nums leading-tight', valueClass)}>{value}</div>
      {sub && <div className="mt-0.5 text-[11px] text-secondary">{sub}</div>}
    </div>
  )
}

// ── 通用 ECharts 容器 ───────────────────────────────────
function Chart({ option, height = 260 }: { option: EChartsOption; height?: number }) {
  const ref = useRef<HTMLDivElement>(null)
  const chartRef = useRef<echarts.ECharts | null>(null)

  useEffect(() => {
    if (!ref.current) return
    const chart = echarts.init(ref.current)
    chartRef.current = chart
    const onResize = () => chart.resize()
    window.addEventListener('resize', onResize)
    return () => {
      window.removeEventListener('resize', onResize)
      chart.dispose()
      chartRef.current = null
    }
  }, [])

  useEffect(() => {
    chartRef.current?.setOption(option, { notMerge: true })
  }, [option])

  return <div ref={ref} style={{ height }} />
}

function baseAxis(dates: string[], ct: ChartTheme) {
  return {
    xAxis: {
      type: 'category' as const,
      data: dates,
      axisLabel: { color: ct.text, fontSize: 10 },
      axisLine: { lineStyle: { color: ct.grid } },
      axisTick: { show: false },
    },
    tooltip: {
      trigger: 'axis' as const,
      backgroundColor: ct.tooltipBg,
      borderColor: ct.tooltipBorder,
      textStyle: { color: ct.tooltipText, fontSize: 11 },
    },
    grid: { left: 44, right: 44, top: 30, bottom: 24 },
    legend: { textStyle: { color: ct.text, fontSize: 11 }, top: 0, icon: 'roundRect', itemWidth: 10, itemHeight: 6 },
  }
}

export function Sentiment() {
  const [days, setDays] = useState<number>(30)
  const [previewSymbol, setPreviewSymbol] = useState<string | null>(null)
  const [previewName, setPreviewName] = useState<string | undefined>(undefined)

  const [heatDim, setHeatDim] = useState<'concept' | 'industry'>('concept')
  const ct = useChartTheme()

  const history = useQuery({
    queryKey: QK.sentimentHistory(days),
    queryFn: () => api.sentimentHistory(days),
  })
  const review = useQuery({
    queryKey: QK.sentimentLimitReview,
    queryFn: () => api.sentimentLimitReview(60),
  })
  const heat = useQuery({
    queryKey: QK.sectorHeat(heatDim),
    queryFn: () => api.sectorHeat(heatDim),
  })

  const series: SentimentDay[] = history.data?.days ?? []
  const today = series.length > 0 ? series[series.length - 1] : null
  const dates = useMemo(() => series.map(d => d.date.slice(5)), [series])

  // 图1: 涨停/炸板 (柱) + 情绪分 (线, 右轴 0-100)
  const limitChart = useMemo<EChartsOption>(() => ({
    ...baseAxis(dates, ct),
    yAxis: [
      {
        type: 'value',
        name: '家数',
        nameTextStyle: { color: ct.text, fontSize: 10 },
        axisLabel: { color: ct.text, fontSize: 10 },
        splitLine: { lineStyle: { color: ct.grid } },
      },
      {
        type: 'value',
        min: 0,
        max: 100,
        name: '情绪分',
        nameTextStyle: { color: ct.text, fontSize: 10 },
        axisLabel: { color: ct.text, fontSize: 10 },
        splitLine: { show: false },
      },
    ],
    series: [
      { name: '涨停', type: 'bar', data: series.map(d => d.limit_up), itemStyle: { color: C.bull, opacity: 0.85 }, barMaxWidth: 14 },
      { name: '炸板', type: 'bar', data: series.map(d => d.broken), itemStyle: { color: C.gray, opacity: 0.7 }, barMaxWidth: 14 },
      { name: '跌停', type: 'bar', data: series.map(d => d.limit_down), itemStyle: { color: C.bear, opacity: 0.7 }, barMaxWidth: 14 },
      {
        name: '情绪分', type: 'line', yAxisIndex: 1, data: series.map(d => d.emotion_score),
        smooth: true, symbol: 'none', lineStyle: { color: C.amber, width: 2 }, itemStyle: { color: C.amber },
      },
    ],
  }), [dates, series, ct])

  // 图2: 赚钱效应 — 昨涨停溢价% / 昨炸板表现% / 晋级率%
  const profitChart = useMemo<EChartsOption>(() => ({
    ...baseAxis(dates, ct),
    yAxis: [{
      type: 'value',
      axisLabel: { color: ct.text, fontSize: 10, formatter: '{value}%' },
      splitLine: { lineStyle: { color: ct.grid } },
    }],
    series: [
      {
        name: '昨涨停今日溢价', type: 'line',
        data: series.map(d => d.yl_avg_pct != null ? +(d.yl_avg_pct * 100).toFixed(2) : null),
        smooth: true, symbol: 'none', lineStyle: { color: C.bull, width: 2 }, itemStyle: { color: C.bull },
        areaStyle: { color: 'rgba(240,68,56,0.08)' },
      },
      {
        name: '昨炸板今日表现', type: 'line',
        data: series.map(d => d.yb_avg_pct != null ? +(d.yb_avg_pct * 100).toFixed(2) : null),
        smooth: true, symbol: 'none', lineStyle: { color: C.gray, width: 1.5, type: 'dashed' }, itemStyle: { color: C.gray },
      },
      {
        name: '晋级率', type: 'line',
        data: series.map(d => d.promo_rate != null ? +(d.promo_rate * 100).toFixed(1) : null),
        smooth: true, symbol: 'none', lineStyle: { color: C.accent, width: 1.5 }, itemStyle: { color: C.accent },
      },
    ],
  }), [dates, series, ct])

  const loading = history.isLoading
  const empty = !loading && series.length === 0

  return (
    <div className="flex h-full flex-col">
      <PageHeader
        title="市场情绪"
        subtitle={history.data?.as_of ? `数据日期 ${history.data.as_of}` : undefined}
        right={
          <div className="flex items-center gap-1">
            {DAY_OPTIONS.map(n => (
              <button
                key={n}
                onClick={() => setDays(n)}
                className={cn(
                  'rounded-md px-2 py-1 text-xs transition-colors',
                  days === n ? 'bg-accent/15 text-accent' : 'text-muted hover:text-foreground',
                )}
              >
                {n}日
              </button>
            ))}
          </div>
        }
      />

      <div className="flex-1 overflow-y-auto px-5 py-4 space-y-4">
        {loading && (
          <div className="flex items-center gap-2 py-16 justify-center text-muted text-sm">
            <Loader2 className="h-4 w-4 animate-spin" /> 计算情绪序列…
          </div>
        )}
        {empty && (
          <EmptyState
            icon={Thermometer}
            title="暂无情绪数据"
            hint="需要先在「设置」运行盘后管道生成 enriched 数据, 情绪序列基于近数月历史自动计算。"
          />
        )}

        {today && (
          <>
            {/* 今日概览 */}
            <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-3 xl:grid-cols-6">
              <StatTile
                label="情绪温度"
                value={<span style={{ color: emotionColor(today.emotion_score) }}>{today.emotion_score}</span>}
                sub={today.emotion_label}
              />
              <StatTile
                label="涨停 / 跌停"
                value={<><span className="text-bull">{today.limit_up}</span><span className="text-muted text-sm"> / </span><span className="text-bear">{today.limit_down}</span></>}
                sub={`炸板 ${today.broken} · 封板率 ${(today.seal_rate * 100).toFixed(0)}%`}
              />
              <StatTile
                label="最高连板"
                value={`${today.max_boards} 板`}
                sub={`2板+ ${today.tier2_plus} 家`}
              />
              <StatTile
                label="昨涨停今日溢价"
                value={fmtPct(today.yl_avg_pct)}
                valueClass={pctClass(today.yl_avg_pct)}
                sub={`样本 ${today.yl_count} 只 · 中位 ${fmtPct(today.yl_median_pct)}`}
              />
              <StatTile
                label="晋级率"
                value={today.promo_rate != null ? `${(today.promo_rate * 100).toFixed(0)}%` : '--'}
                sub="昨日涨停今日继续涨停"
              />
              <StatTile
                label="涨跌家数"
                value={<><span className="text-bull">{today.up}</span><span className="text-muted text-sm"> / </span><span className="text-bear">{today.down}</span></>}
                sub={`成交 ${fmtAmountYi(today.amount)}`}
              />
            </div>

            {/* 涨停/炸板 + 情绪分 */}
            <section className="rounded-card border border-border bg-surface/80 p-3">
              <h2 className="mb-1 text-sm font-medium">涨停梯队与情绪分</h2>
              <Chart option={limitChart} height={280} />
            </section>

            {/* 赚钱效应 */}
            <section className="rounded-card border border-border bg-surface/80 p-3">
              <h2 className="mb-1 text-sm font-medium">打板赚钱效应</h2>
              <p className="mb-1 text-[11px] text-muted">昨日涨停股的今日平均涨幅 (打板溢价) · 昨日炸板股今日表现 · 连板晋级率</p>
              <Chart option={profitChart} height={240} />
            </section>

            {/* 板块热度 (概念/行业聚合 + 5分钟涨速) */}
            <section className="rounded-card border border-border bg-surface/80 p-3">
              <div className="mb-2 flex items-center justify-between">
                <h2 className="text-sm font-medium">
                  板块热度
                  <span className="ml-2 text-[11px] font-normal text-muted">按涨幅排序 · 盘中显示 5 分钟涨速</span>
                </h2>
                <div className="flex items-center gap-1">
                  {(['concept', 'industry'] as const).map(d => (
                    <button
                      key={d}
                      onClick={() => setHeatDim(d)}
                      className={cn(
                        'rounded-md px-2 py-1 text-xs transition-colors',
                        heatDim === d ? 'bg-accent/15 text-accent' : 'text-muted hover:text-foreground',
                      )}
                    >
                      {d === 'concept' ? '概念' : '行业'}
                    </button>
                  ))}
                </div>
              </div>
              {heat.data && heat.data.mapping_ready === false ? (
                <div className="py-6 text-center text-xs text-muted">
                  尚未获取{heatDim === 'concept' ? '概念' : '行业'}成分数据 — 请先到「{heatDim === 'concept' ? '概念分析' : '行业分析'}」页点「获取数据」
                </div>
              ) : (heat.data?.rows?.length ?? 0) === 0 ? (
                <div className="py-6 text-center text-xs text-muted">暂无板块数据</div>
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full text-xs">
                    <thead>
                      <tr className="border-b border-border text-muted">
                        <th className="px-2 py-1.5 text-left font-normal">板块</th>
                        <th className="px-2 py-1.5 text-right font-normal">日内涨幅</th>
                        <th className="px-2 py-1.5 text-right font-normal">5分钟涨速</th>
                        <th className="px-2 py-1.5 text-right font-normal">上涨/家数</th>
                        <th className="px-2 py-1.5 text-right font-normal">涨停</th>
                        <th className="px-2 py-1.5 text-left font-normal">领涨</th>
                      </tr>
                    </thead>
                    <tbody>
                      {(heat.data?.rows ?? []).slice(0, 20).map(r => (
                        <tr key={r.sector} className="border-b border-border/40">
                          <td className="px-2 py-1.5 font-medium">{r.sector}</td>
                          <td className={cn('px-2 py-1.5 text-right tabular-nums', pctClass(r.avg_pct))}>
                            {fmtPct(r.avg_pct, 2)}
                          </td>
                          <td className={cn('px-2 py-1.5 text-right tabular-nums', pctClass(r.delta_5m))}>
                            {r.delta_5m != null ? fmtPct(r.delta_5m, 2) : '--'}
                          </td>
                          <td className="px-2 py-1.5 text-right tabular-nums text-secondary">
                            {r.up}/{r.count}
                          </td>
                          <td className="px-2 py-1.5 text-right tabular-nums">
                            {r.limit_up > 0 ? <span className="text-bull">{r.limit_up}</span> : <span className="text-muted">0</span>}
                          </td>
                          <td className="px-2 py-1.5 text-secondary">
                            {r.top.slice(0, 3).map(t => (
                              <button
                                key={t.symbol}
                                onClick={() => { setPreviewSymbol(t.symbol); setPreviewName(t.name ?? undefined) }}
                                className="mr-2 cursor-pointer hover:text-foreground"
                              >
                                {t.name ?? t.symbol}
                                <span className={cn('ml-0.5', pctClass(t.change_pct))}>{fmtPct(t.change_pct, 1)}</span>
                              </button>
                            ))}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </section>

            {/* 昨日涨停今日表现 */}
            <section className="rounded-card border border-border bg-surface/80 p-3">
              <h2 className="mb-2 text-sm font-medium">
                昨日涨停股今日表现
                {review.data?.prev_date && (
                  <span className="ml-2 text-[11px] font-normal text-muted">昨日 {review.data.prev_date}</span>
                )}
              </h2>
              {(review.data?.rows?.length ?? 0) === 0 ? (
                <div className="py-6 text-center text-xs text-muted">暂无数据</div>
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full text-xs">
                    <thead>
                      <tr className="border-b border-border text-muted">
                        <th className="px-2 py-1.5 text-left font-normal">代码</th>
                        <th className="px-2 py-1.5 text-left font-normal">名称</th>
                        <th className="px-2 py-1.5 text-right font-normal">昨日连板</th>
                        <th className="px-2 py-1.5 text-right font-normal">今日涨幅</th>
                        <th className="px-2 py-1.5 text-right font-normal">今日再板</th>
                        <th className="px-2 py-1.5 text-right font-normal">成交额</th>
                      </tr>
                    </thead>
                    <tbody>
                      {(review.data?.rows ?? []).map(r => (
                        <tr
                          key={r.symbol}
                          className="cursor-pointer border-b border-border/40 transition-colors hover:bg-elevated/60"
                          onClick={() => { setPreviewSymbol(r.symbol); setPreviewName(r.name ?? undefined) }}
                        >
                          <td className="px-2 py-1.5 tabular-nums text-secondary">{r.symbol}</td>
                          <td className="px-2 py-1.5">{r.name ?? '--'}</td>
                          <td className="px-2 py-1.5 text-right tabular-nums">{r.boards} 板</td>
                          <td className={cn('px-2 py-1.5 text-right tabular-nums font-medium', pctClass(r.change_pct))}>
                            {fmtPct(r.change_pct, 2)}
                          </td>
                          <td className="px-2 py-1.5 text-right">
                            {r.limit_up_today && (
                              <span className="rounded bg-bull/15 px-1.5 py-0.5 text-[10px] text-bull">涨停</span>
                            )}
                          </td>
                          <td className="px-2 py-1.5 text-right tabular-nums text-secondary">{fmtAmountYi(r.amount)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </section>
          </>
        )}
      </div>

      <StockPreviewDialog
        symbol={previewSymbol}
        name={previewName}
        onClose={() => setPreviewSymbol(null)}
      />
    </div>
  )
}
