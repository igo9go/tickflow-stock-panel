// 7x24 快讯页 — 新闻流 + AI 情绪标签 + 自选股关联
//
// 服务默认关闭 (非官方数据源, 用户手动开启)。开启后后端 90s 轮询,
// 前端 30s refetch; AI 已配置时快讯自动带情绪标签 (利好/利空/中性)。
import { useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Loader2, Newspaper, RefreshCw, Star } from 'lucide-react'
import { api, type NewsItem } from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { PageHeader } from '@/components/PageHeader'
import { EmptyState } from '@/components/EmptyState'
import { StockPreviewDialog } from '@/components/StockPreviewDialog'
import { cn } from '@/lib/cn'

type Filter = 'all' | 'pos' | 'neg' | 'watchlist'

const FILTERS: { key: Filter; label: string }[] = [
  { key: 'all', label: '全部' },
  { key: 'pos', label: '利好' },
  { key: 'neg', label: '利空' },
  { key: 'watchlist', label: '自选相关' },
]

const SENTI_BADGE: Record<string, { label: string; cls: string }> = {
  pos: { label: '利好', cls: 'bg-bull/15 text-bull' },
  neg: { label: '利空', cls: 'bg-bear/15 text-bear' },
  neu: { label: '中性', cls: 'bg-elevated text-muted' },
}

function fmtTime(ts: number) {
  if (!ts) return '--'
  const d = new Date(ts)
  const today = new Date()
  const sameDay = d.toDateString() === today.toDateString()
  const hm = `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
  return sameDay ? hm : `${d.getMonth() + 1}/${d.getDate()} ${hm}`
}

function NewsRow({ item, onPreview }: { item: NewsItem; onPreview: (sym: string) => void }) {
  const badge = item.sentiment ? SENTI_BADGE[item.sentiment] : null
  return (
    <div className="flex gap-3 border-b border-border/40 px-1 py-2.5">
      <div className="w-14 shrink-0 pt-0.5 text-right text-[11px] tabular-nums text-muted">
        {fmtTime(item.ts)}
      </div>
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-1.5">
          {badge && (
            <span className={cn('rounded px-1.5 py-0.5 text-[10px] shrink-0', badge.cls)}>
              {badge.label}{(item.strength ?? 0) >= 3 ? '⁺' : ''}
            </span>
          )}
          {(item.matched_symbols?.length ?? 0) > 0 && (
            <span className="inline-flex items-center gap-0.5 rounded bg-amber-400/15 px-1.5 py-0.5 text-[10px] text-amber-400 shrink-0">
              <Star className="h-2.5 w-2.5" />自选
            </span>
          )}
          <span className="text-xs font-medium leading-5">{item.title}</span>
        </div>
        {item.content && item.content !== item.title && (
          <p className="mt-0.5 line-clamp-3 text-[11px] leading-relaxed text-secondary">{item.content}</p>
        )}
        {((item.tags?.length ?? 0) > 0 || (item.matched_symbols?.length ?? 0) > 0) && (
          <div className="mt-1 flex flex-wrap items-center gap-1.5">
            {(item.matched_symbols ?? []).map(sym => (
              <button
                key={sym}
                onClick={() => onPreview(sym)}
                className="rounded bg-elevated px-1.5 py-0.5 font-mono text-[10px] text-secondary hover:text-foreground cursor-pointer"
              >
                {sym}
              </button>
            ))}
            {(item.tags ?? []).map(t => (
              <span key={t} className="text-[10px] text-muted">#{t}</span>
            ))}
          </div>
        )}
      </div>
    </div>
  )
}

export function News() {
  const qc = useQueryClient()
  const [filter, setFilter] = useState<Filter>('all')
  const [previewSymbol, setPreviewSymbol] = useState<string | null>(null)

  const query = useQuery({
    queryKey: QK.newsList(filter),
    queryFn: () => api.newsList({
      limit: 200,
      sentiment: filter === 'pos' || filter === 'neg' ? filter : undefined,
      watchlistOnly: filter === 'watchlist',
    }),
    refetchInterval: q => (q.state.data?.enabled ? 30_000 : false),
  })

  const invalidate = () => qc.invalidateQueries({ queryKey: ['news-list'] })

  const toggleEnabled = useMutation({
    mutationFn: (enabled: boolean) => api.newsConfig({ enabled }),
    onSuccess: invalidate,
  })
  const toggleAlert = useMutation({
    mutationFn: (alert_watchlist: boolean) => api.newsConfig({ alert_watchlist }),
    onSuccess: invalidate,
  })
  const refresh = useMutation({
    mutationFn: () => api.newsRefresh(),
    onSuccess: invalidate,
  })

  const data = query.data
  const items = useMemo(() => data?.items ?? [], [data])

  return (
    <div className="flex h-full flex-col">
      <PageHeader
        title="快讯"
        subtitle={data?.enabled ? (data.ai_enabled ? 'AI 情绪标注已启用' : '未配置 AI, 无情绪标签') : undefined}
        right={
          <div className="flex items-center gap-2">
            {data?.enabled && (
              <>
                <label className="flex items-center gap-1.5 text-[11px] text-muted cursor-pointer select-none">
                  <input
                    type="checkbox"
                    checked={!!data?.alert_watchlist}
                    onChange={e => toggleAlert.mutate(e.target.checked)}
                    className="h-3 w-3 accent-accent cursor-pointer"
                  />
                  自选股提醒
                </label>
                <button
                  onClick={() => refresh.mutate()}
                  disabled={refresh.isPending}
                  className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-xs text-muted hover:text-foreground disabled:opacity-50 cursor-pointer"
                >
                  <RefreshCw className={cn('h-3.5 w-3.5', refresh.isPending && 'animate-spin')} />
                  刷新
                </button>
                <button
                  onClick={() => toggleEnabled.mutate(false)}
                  className="rounded-md px-2 py-1 text-xs text-muted hover:text-danger cursor-pointer"
                >
                  停用
                </button>
              </>
            )}
          </div>
        }
      />

      <div className="flex-1 overflow-y-auto px-5 py-3">
        {query.isLoading && (
          <div className="flex items-center justify-center gap-2 py-16 text-sm text-muted">
            <Loader2 className="h-4 w-4 animate-spin" /> 加载中…
          </div>
        )}

        {data && !data.enabled && (
          <div className="mx-auto max-w-md py-10 text-center">
            <Newspaper className="mx-auto h-10 w-10 text-muted" strokeWidth={1.5} />
            <h2 className="mt-4 text-base font-medium">7x24 快讯未开启</h2>
            <p className="mt-2 text-sm leading-relaxed text-secondary">
              开启后自动拉取财经快讯 (东方财富 / 新浪 7x24, 非官方接口, 失败自动降级)。
              {data.ai_enabled ? ' 已配置 AI, 快讯将自动标注利好/利空。' : ' 配置 AI 后可自动标注利好/利空。'}
            </p>
            <button
              onClick={() => toggleEnabled.mutate(true)}
              disabled={toggleEnabled.isPending}
              className="mt-4 rounded-btn bg-accent px-4 py-1.5 text-xs font-medium text-base disabled:opacity-50 cursor-pointer"
            >
              开启快讯
            </button>
          </div>
        )}

        {data?.enabled && (
          <>
            <div className="mb-2 flex items-center gap-1">
              {FILTERS.map(f => (
                <button
                  key={f.key}
                  onClick={() => setFilter(f.key)}
                  className={cn(
                    'rounded-md px-2 py-1 text-xs transition-colors cursor-pointer',
                    filter === f.key ? 'bg-accent/15 text-accent' : 'text-muted hover:text-foreground',
                  )}
                >
                  {f.label}
                </button>
              ))}
              {data.last_error && (
                <span className="ml-auto text-[11px] text-warning">{data.last_error}</span>
              )}
            </div>

            {items.length === 0 ? (
              <EmptyState
                icon={Newspaper}
                title="暂无快讯"
                hint="服务已开启, 等待下一轮拉取; 也可以点右上角「刷新」手动拉取一次。"
              />
            ) : (
              <div>
                {items.map(it => (
                  <NewsRow key={it.id} item={it} onPreview={setPreviewSymbol} />
                ))}
              </div>
            )}
          </>
        )}
      </div>

      <StockPreviewDialog symbol={previewSymbol} name={undefined} onClose={() => setPreviewSymbol(null)} />
    </div>
  )
}
