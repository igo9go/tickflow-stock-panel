// 全球市场页 — 美/日/韩/港 指数 + A50 期货 (隔夜外盘, A股开盘情绪参考)
//
// 数据: /api/world/quotes (新浪国际行情, 非官方, 60s 后端缓存)。
// 失败时后端回退上次成功结果 (stale), 页面顶部提示数据可能滞后。
import { useQuery } from '@tanstack/react-query'
import { Globe, Loader2 } from 'lucide-react'
import { api, type WorldQuoteRow } from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { PageHeader } from '@/components/PageHeader'
import { EmptyState } from '@/components/EmptyState'
import { cn } from '@/lib/cn'

const REGION_LABEL: Record<string, string> = {
  cn: '中国相关', us: '美股', asia: '亚太',
}
const REGION_ORDER = ['cn', 'us', 'asia'] as const

function fmtPct(v: number | null | undefined) {
  if (v == null || Number.isNaN(Number(v))) return '--'
  const n = Number(v) * 100
  return `${n >= 0 ? '+' : ''}${n.toFixed(2)}%`
}

function fmtPrice(v: number) {
  return v >= 10000 ? v.toLocaleString('zh-CN', { maximumFractionDigits: 1 }) : v.toFixed(2)
}

function pctClass(v: number | null | undefined) {
  if (v == null) return 'text-muted'
  return Number(v) > 0 ? 'text-bull' : Number(v) < 0 ? 'text-bear' : 'text-muted'
}

function QuoteTile({ row }: { row: WorldQuoteRow }) {
  return (
    <div className="min-w-0 rounded-card border border-border bg-surface/80 px-4 py-3">
      <div className="text-xs text-secondary">{row.name}</div>
      <div className="mt-1.5 text-xl font-semibold tabular-nums leading-tight">{fmtPrice(row.price)}</div>
      <div className={cn('mt-1 text-sm font-medium tabular-nums', pctClass(row.change_pct))}>
        {fmtPct(row.change_pct)}
        {row.change_amount != null && (
          <span className="ml-2 text-xs font-normal opacity-80">
            {row.change_amount >= 0 ? '+' : ''}{row.change_amount.toFixed(2)}
          </span>
        )}
      </div>
    </div>
  )
}

export function Global() {
  const query = useQuery({
    queryKey: QK.worldQuotes,
    queryFn: api.worldQuotes,
    refetchInterval: 60_000,
  })

  const data = query.data
  const rows = data?.rows ?? []

  return (
    <div className="flex h-full flex-col">
      <PageHeader
        title="全球市场"
        subtitle={data?.updated_at ? `更新于 ${new Date(data.updated_at).toLocaleTimeString('zh-CN')}` : undefined}
        titleExtra={data?.stale ? (
          <span className="rounded bg-warning/15 px-1.5 py-0.5 text-[10px] text-warning">数据源暂不可用 · 显示上次结果</span>
        ) : undefined}
      />

      <div className="flex-1 overflow-y-auto px-5 py-4 space-y-5">
        {query.isLoading && (
          <div className="flex items-center justify-center gap-2 py-16 text-sm text-muted">
            <Loader2 className="h-4 w-4 animate-spin" /> 拉取全球行情…
          </div>
        )}

        {!query.isLoading && rows.length === 0 && (
          <EmptyState
            icon={Globe}
            title="暂无全球行情"
            hint={data?.error ? `数据源错误: ${data.error}` : '数据源暂时不可用, 稍后自动重试。'}
          />
        )}

        {REGION_ORDER.map(region => {
          const group = rows.filter(r => r.region === region)
          if (group.length === 0) return null
          return (
            <section key={region}>
              <h2 className="mb-2 text-sm font-medium text-secondary">{REGION_LABEL[region]}</h2>
              <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 xl:grid-cols-4">
                {group.map(r => <QuoteTile key={r.code} row={r} />)}
              </div>
            </section>
          )
        })}

        {rows.length > 0 && (
          <p className="text-[11px] leading-relaxed text-muted">
            数据来自新浪财经国际行情 (非官方接口, 延迟数分钟级, 仅供参考)。
            A50 期货接近 24 小时交易, 是 A股盘前情绪最直接的参考; 美股为隔夜收盘/盘中数据。
          </p>
        )}
      </div>
    </div>
  )
}
