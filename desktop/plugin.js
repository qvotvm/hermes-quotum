import { host, useQuery, useValue, gatewayActivationEpoch, ROUTES_AREA, SIDEBAR_NAV_AREA, STATUSBAR_AREAS, MODEL_MENU_ROW_AREA } from '@hermes/plugin-sdk'
import { useEffect, useState } from 'react'
import { jsx, jsxs } from 'react/jsx-runtime'

const page = '/quotum'
const TIERS = ['Copper', 'Silver', 'Gold', 'Diamond', 'Olympian']
const MODELS = {
  'officina-qwen4-35b': 'Qwen 4 35B A3B',
  'officina-inkling-2-mini': 'Inkling 2 Mini',
  'officina-gemma-4-31b': 'Gemma 4 31B Uncensored',
  'officina-deepseek-v4-1-flash': 'DeepSeek V4.1 Flash 1017 Uncensored',
}
const ALIASES = { 'officina-qwen4-35b-a3b': 'officina-qwen4-35b', 'officina-deepseek-v4-1-flash-1017-uncensored': 'officina-deepseek-v4-1-flash', 'officina-gemma-4-31b-uncensored': 'officina-gemma-4-31b' }

// The model menu decorator is synchronous; it reads the last quota the page or the chip fetched.
let lastQuota = null

const usd = n => typeof n === 'number' ? `$${n.toFixed(n < 10 ? 4 : 2)}` : '-'
const short = n => n >= 1e6 ? `${(n / 1e6).toFixed(n >= 1e7 ? 0 : 1)}M` : n >= 1e3 ? `${Math.round(n / 1e3)}k` : String(n)
const pct = (a, b) => b > 0 ? Math.max(0, Math.min(100, (a / b) * 100)) : 0

function until(iso, now) {
  const ms = Date.parse(iso) - now
  if (!Number.isFinite(ms)) return null
  if (ms <= 0) return 'ringing now'
  const h = Math.floor(ms / 3600000), m = Math.floor((ms % 3600000) / 60000)
  return h ? `${h}h ${m}m` : `${m}m`
}

function useNow() {
  const [now, setNow] = useState(Date.now())
  useEffect(() => { const t = setInterval(() => setNow(Date.now()), 30000); return () => clearInterval(t) }, [])
  return now
}

function useDesk(ctx) {
  const profile = useValue(host.state.profile)
  const gateway = useValue(host.state.gateway)
  const q = useQuery({
    queryKey: ['quotum', 'desk', profile, gateway, gatewayActivationEpoch()],
    queryFn: () => ctx.rest('/desk'),
    refetchInterval: 60000,
    retry: false,
  })
  if (q.data?.quota) lastQuota = q.data.quota
  return q
}

function Bar({ value, tone = 'var(--ui-accent)', label }) {
  return jsx('div', {
    role: 'meter', 'aria-label': label, 'aria-valuemin': 0, 'aria-valuemax': 100, 'aria-valuenow': Math.round(value),
    style: { height: '6px', borderRadius: '3px', background: 'var(--ui-bg-quaternary, rgba(127,127,127,.18))', overflow: 'hidden' },
    children: jsx('div', { style: { width: `${value}%`, height: '100%', borderRadius: '3px', background: tone, transition: 'width .4s ease' } }),
  })
}

function Section({ title, aside, children }) {
  return jsxs('section', {
    className: 'border-t border-(--ui-stroke-tertiary) pt-5 pb-7',
    children: [
      jsxs('div', { className: 'mb-4 flex items-baseline justify-between gap-4', children: [
        jsx('h2', { className: 'text-xs font-medium uppercase tracking-wider text-(--ui-text-tertiary)', children: title }),
        aside ? jsx('span', { className: 'text-xs text-(--ui-text-tertiary)', children: aside }) : null,
      ] }),
      children,
    ],
  })
}

function Cap({ seat }) {
  const spent = seat.spentUsd ?? 0, cap = seat.capUsd ?? 0, left = seat.leftUsd ?? Math.max(0, cap - spent)
  const low = cap > 0 && left / cap < 0.15
  return jsxs('div', { children: [
    jsxs('div', { className: 'mb-3 flex items-baseline gap-3', children: [
      jsx('span', { className: 'text-4xl font-semibold tabular-nums text-(--ui-text-primary)', children: usd(left) }),
      jsx('span', { className: 'text-sm text-(--ui-text-secondary)', children: `left of ${usd(cap)} this session` }),
    ] }),
    jsx(Bar, { value: pct(left, cap), tone: low ? 'var(--ui-yellow)' : 'var(--ui-accent)', label: 'session cap left' }),
    jsx('p', { className: 'mt-2 text-xs text-(--ui-text-tertiary) tabular-nums', children: `spent ${usd(spent)} · Venice and paid Officina share this cap` }),
  ] })
}

function Quota({ quota }) {
  const rows = Object.entries(quota.quotas ?? {}).sort((a, b) => b[1].limit - a[1].limit)
  if (!rows.length) return jsx('p', { className: 'text-(--ui-text-secondary)', children: 'no free Officina quota on this seat.' })
  return jsx('ul', { className: 'grid gap-4', children: rows.map(([id, q]) => {
    const out = q.left <= 0
    return jsxs('li', { children: [
      jsxs('div', { className: 'mb-1.5 flex items-baseline justify-between gap-4', children: [
        jsx('span', { className: 'min-w-0 text-sm text-(--ui-text-primary)', children: MODELS[id] ?? id.replace(/^officina-/, '') }),
        jsx('span', { className: `shrink-0 whitespace-nowrap text-xs tabular-nums ${out ? 'text-(--ui-yellow)' : 'text-(--ui-text-secondary)'}`, children: out ? 'used up · paid from the cap until the bell' : `${short(q.left)} of ${short(q.limit)} tokens left` }),
      ] }),
      jsx(Bar, { value: pct(q.left, q.limit), tone: out ? 'var(--ui-yellow)' : 'var(--ui-green)', label: `${MODELS[id] ?? id} free tokens left` }),
    ] }, id)
  }) })
}

function Payg({ payg }) {
  if (!payg) return jsxs('p', { className: 'text-sm text-(--ui-text-secondary)', children: ['no pay as you go key in this profile. ', jsx('a', { href: 'https://quotum.org/payg', className: 'underline underline-offset-2', children: 'quotum.org/payg' })] })
  if (payg.error) return jsx('p', { className: 'text-sm text-(--ui-text-secondary)', children: payg.error })
  const b = payg.balance ?? {}
  const cell = (k, v) => jsxs('div', { children: [
    jsx('div', { className: 'text-xs text-(--ui-text-tertiary)', children: k }),
    jsx('div', { className: 'text-lg tabular-nums text-(--ui-text-primary)', children: usd(v) }),
  ] }, k)
  return jsxs('div', { children: [
    jsx('div', { className: 'grid grid-cols-3 gap-6', children: [cell('available', b.availableUsd), cell('held', b.heldUsd), cell('spent', b.spentUsd)] }),
    payg.frozen ? jsx('p', { className: 'mt-2 text-xs text-(--ui-red)', children: 'balance frozen. contact the operator at quotum.org/payg.' }) : null,
  ] })
}

function sealRows(record) {
  const held = record?.record?.seals ?? {}, counts = record?.record?.counts ?? {}, rarity = record?.rarity ?? {}
  return (record?.catalog ?? []).filter(s => !s.secret || held[s.id] > 0).map(s => {
    const tier = Math.min(held[s.id] ?? 0, s.tiers.length)
    return { ...s, tier, count: counts[s.id] ?? 0, next: s.tiers[tier] ?? null, rarity: rarity[s.id], art: tier > 0 ? `${s.id}-${TIERS[tier - 1].toLowerCase()}` : null }
  }).sort((a, b) => b.tier - a.tier || (a.rarity ?? 1) - (b.rarity ?? 1))
}

function Seals({ ctx, record }) {
  const rows = sealRows(record)
  const names = rows.map(r => r.art).filter(Boolean).join(',')
  const art = useQuery({ queryKey: ['quotum', 'seal-art', names], queryFn: () => ctx.rest(`/seal-art?names=${encodeURIComponent(names)}`), enabled: !!names, staleTime: Infinity, retry: false }).data?.art ?? {}
  const secrets = (record?.catalog ?? []).filter(s => s.secret && !(record?.record?.seals?.[s.id] > 0)).length
  return jsxs('div', { children: [
    jsx('ul', { className: 'grid gap-x-4 gap-y-5', style: { gridTemplateColumns: 'repeat(auto-fill, minmax(210px, 1fr))' }, children: rows.map(r => jsxs('li', {
      className: 'flex items-start gap-3', style: { opacity: r.tier ? 1 : 0.55 },
      title: r.description ?? undefined,
      children: [
        r.art && art[r.art]
          ? jsx('img', { src: art[r.art], alt: '', width: 44, height: 44, style: { flex: 'none', width: '44px', height: '44px' } })
          : jsx('span', { 'aria-hidden': true, className: 'text-sm text-(--ui-text-secondary)', style: { flex: 'none', width: '44px', height: '44px', borderRadius: '50%', border: r.tier ? '1px solid var(--ui-stroke-secondary)' : '1px dashed var(--ui-stroke-secondary)', display: 'flex', alignItems: 'center', justifyContent: 'center' }, children: r.tier ? TIERS[r.tier - 1][0] : null }),
        jsxs('div', { className: 'min-w-0', children: [
          jsx('div', { className: 'text-sm leading-snug text-(--ui-text-primary)', children: r.name ?? r.id }),
          jsx('div', { className: 'text-xs text-(--ui-text-secondary)', children: r.tier ? TIERS[r.tier - 1] : 'not yet' }),
          jsx('div', { className: 'text-xs tabular-nums text-(--ui-text-tertiary)', children: r.next ? `${r.count.toLocaleString()} so far · ${TIERS[r.tier]}\u00a0at\u00a0${r.next.toLocaleString()}` : `${r.count.toLocaleString()} so far · top tier` }),
          r.tier > 0 && typeof r.rarity === 'number' && r.rarity > 0 && record?.count > 0 ? jsx('div', { className: 'text-xs tabular-nums text-(--ui-text-tertiary)', children: `held by ${Math.round(r.rarity * record.count).toLocaleString()}\u00a0of\u00a0${record.count.toLocaleString()}\u00a0wallets` }) : null,
        ] }),
      ],
    }, r.id)) }),
    secrets ? jsx('p', { className: 'mt-5 text-xs text-(--ui-text-tertiary)', children: `${secrets} secret seal${secrets > 1 ? 's' : ''} stay hidden until the first signal.` }) : null,
  ] })
}

function Desk({ ctx }) {
  const q = useDesk(ctx), now = useNow(), d = q.data
  const bell = d?.seat?.bellAt ?? d?.quota?.resetAt
  const seatNo = d?.seat?.seat ?? d?.quota?.seat ?? d?.record?.seat
  return jsx('main', {
    className: 'flex-1 min-h-0 overflow-auto text-sm text-(--ui-text-primary)',
    children: jsxs('div', { className: 'mx-auto px-8 py-8', style: { maxWidth: '760px' }, children: [
      jsxs('header', { className: 'mb-6 flex items-end justify-between gap-6', children: [
        jsxs('div', { children: [
          jsx('h1', { className: 'text-2xl font-semibold', children: 'quotum' }),
          jsx('p', { className: 'mt-1 text-(--ui-text-secondary)', children: seatNo ? `seat ${seatNo}${d?.record?.wallet ? ` · ${d.record.wallet.slice(0, 6)}…${d.record.wallet.slice(-4)}` : ''}` : 'your seat, its free quota and its record' }),
        ] }),
        bell ? jsxs('div', { className: 'text-right', children: [
          jsx('div', { className: 'text-xs text-(--ui-text-tertiary)', children: 'next bell' }),
          jsx('div', { className: 'text-lg tabular-nums', children: until(bell, now) }),
        ] }) : null,
      ] }),
      q.isError ? jsx('p', { role: 'alert', className: 'text-(--ui-text-secondary)', children: 'the quotum backend did not answer. enable the quotum plugin in this profile, then reopen this page.' })
        : q.isLoading ? jsx('p', { role: 'status', className: 'text-(--ui-text-secondary)', children: 'reading your seat' })
          : d?.error ? jsx('p', { role: 'alert', className: 'text-(--ui-text-secondary)', children: d.error })
            : jsxs('div', { children: [
              d.seat ? jsx(Section, { title: 'Session cap', aside: 'resets with the bell', children: jsx(Cap, { seat: d.seat }) })
                : d.seatError ? jsx(Section, { title: 'Session cap', children: jsx('p', { className: 'text-(--ui-text-secondary)', children: d.seatError }) }) : null,
              d.quota ? jsx(Section, { title: 'Officina free tokens', aside: 'per model, this session', children: jsx(Quota, { quota: d.quota }) }) : null,
              jsx(Section, { title: 'Pay as you go', children: jsx(Payg, { payg: d.payg }) }),
              d.record ? jsx(Section, { title: 'Seals', aside: 'counted from chain logs and bell receipts', children: jsx(Seals, { ctx, record: d.record }) })
                : d.recordError ? jsx(Section, { title: 'Seals', children: jsx('p', { className: 'text-(--ui-text-secondary)', children: d.recordError }) }) : null,
            ] }),
      jsxs('footer', { className: 'mt-2 flex justify-between gap-4 text-xs text-(--ui-text-quaternary)', children: [
        jsx('span', { children: `quotum plugin ${d?.version ?? ''} · community plugin, not affiliated with Nous Research` }),
        jsx('button', { type: 'button', onClick: () => q.refetch(), disabled: q.isFetching, className: 'underline underline-offset-2 disabled:opacity-50 focus-visible:outline focus-visible:outline-(--ui-accent)', children: q.isFetching ? 'reading' : 'refresh' }),
      ] }),
    ] }),
  })
}

function Chip({ ctx }) {
  const { data, isError } = useDesk(ctx), now = useNow()
  const left = data?.seat?.leftUsd, bell = data?.seat?.bellAt ?? data?.quota?.resetAt
  const label = isError || data?.error ? 'quotum' : typeof left === 'number' ? `quotum ${usd(left)} left${bell ? ` · bell ${until(bell, now)}` : ''}` : 'quotum'
  return jsx('button', {
    type: 'button', onClick: () => host.navigate(page),
    className: 'px-2 text-xs tabular-nums text-(--ui-text-secondary) focus-visible:outline focus-visible:outline-(--ui-accent)',
    'aria-label': `${label}. Open the quotum page`, children: label,
  })
}

function decorate({ provider, model }) {
  if (provider !== 'quotum' || !lastQuota) return null
  const q = lastQuota.quotas?.[ALIASES[model] ?? model]
  if (!q) return null
  return { badge: q.left > 0 ? `free ${short(q.left)}` : 'paid' }
}

export default {
  id: 'quotum',
  name: 'quotum',
  defaultEnabled: true,
  register(ctx) {
    ctx.registerMany([
      { id: 'desk', area: ROUTES_AREA, data: { path: page }, render: () => jsx(Desk, { ctx }) },
      { id: 'nav', area: SIDEBAR_NAV_AREA, data: { path: page, label: 'quotum', codicon: 'pulse' } },
      { id: 'chip', area: STATUSBAR_AREAS.right, order: 124, render: () => jsx(Chip, { ctx }) },
      { id: 'model-row', area: MODEL_MENU_ROW_AREA, data: { decorate } },
    ])
  },
}
