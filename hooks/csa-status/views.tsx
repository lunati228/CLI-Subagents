// What the band and the panes draw, from view models built in data.ts. No state is read here:
// register.tsx gathers it and passes the presses in.
import type { Elements } from 'claude-code'

import type { AgentRow, CostSummary, Gauge, QuotaRow, QuotaSection, SpendRow, Tightest } from './data'
import { bar, percentUsed, spendBar, usd, usedTone } from './data'

type Ui = Elements['desktop']
type Press = () => void | Promise<unknown>

// One spacing scale for every view: `xs` inside a cluster, `sm` between lines of one row, `md`
// between rows, `lg` between sections. The Usage pane keeps its bars aligned by column.
const PANE_GAUGE_PX = 56
const ROW_LIMIT = 3

// ---------------------------------------------------------------------------------------------
// The band: context and session, quota windows, then activity and actions.

export type BandModel = {
  context: { percent: number | null; tokens: string | null }
  cache: { hit: number | null; turn: string; idle: string | null; isCold: boolean } | null
  five: Gauge | null
  week: Gauge | null
  agents: number | null
  session: { age: string; prompts: number } | null
  cost: number | null
  csaMissing: boolean
}

// The band is a quiet strip under the prompt, so it holds three type tiers mostly by weight and
// colour: value (semibold, primary, tabular), label (regular, dimmed) and meta (footnote, dimmed).
// Every meter row shares one grid of label, track, value and meta columns. Where resets show,
// both halves of the quota row repeat it from the 50% line, where the session figures above
// also start; narrower (but not compact), "Week" starts in the meta column, under the token count. The live
// band's cells are about 7.5 CSS px; see the band-polish and band-final comparisons.
const BAND_CELL_PX = 7.5
const BAND_TRACK_HEIGHT = 10
const BAND_COLUMNS = { resets: 97, used: 54, prompts: 62, turn: 60, idle: 52, age: 44 }
// Grid columns in cells: the longest label ("Context") and value ("100% used").
const BAND_LABEL_CELLS = 7
const BAND_VALUE_CELLS = 10
// What else a half holds, in CSS px: three `xs` gaps inside a meter, an `md` gutter before the
// next half and, where resets show, the longest meta text ("resets in 6d 23h").
const BAND_GAPS_PX = 3 * 8 + 16
const BAND_META_PX = 104
const BAND_TRACK_MAX_PX = 320

export const band = (ui: Ui, columns: number, m: BandModel, press: { agents: Press; usage: Press; cost: Press }) => {
  const { Box, Button, Svg, Text } = ui
  const compact = columns < BAND_COLUMNS.used
  const showResets = columns >= BAND_COLUMNS.resets
  const valueSize = compact ? 'body' : 'heading'
  const halfPx = Math.floor(columns * BAND_CELL_PX / 2)
  const fixedPx = compact ? 116 : (BAND_LABEL_CELLS + BAND_VALUE_CELLS) * BAND_CELL_PX + BAND_GAPS_PX +
    (showResets ? BAND_META_PX : 0)
  const barPx = Math.max(12, Math.min(BAND_TRACK_MAX_PX, Math.floor(halfPx - fixedPx)))
  const quotaLoading = m.five === null && m.week === null
  // Between the compact and resets widths, "Week" follows "5h" straight after its value column.
  const weekInMeta = !compact && !showResets
  const label = (text: string) => (
    <Box minWidth={compact ? undefined : BAND_LABEL_CELLS} flexShrink={0}>
      <Text key={`csa-band-label-${text}`} size={compact ? 'footnote' : 'body'} weight="regular" dimColor>{text}</Text>
    </Box>
  )
  const meter = (name: string, used: number | null, detail: string | null, loading: boolean, quota = false) => (
    <Box key={`csa-band-${name}`} flexDirection="row" alignItems="center" columnGap="xs" flexShrink={0}>
      {label(name)}
      <Svg source={bar(used, barPx, false, BAND_TRACK_HEIGHT)}
        alt={used === null ? `${name} ${loading ? 'loading' : 'unavailable'}` : `${name} ${used}% used`}
        width={barPx} height={BAND_TRACK_HEIGHT} />
      <Box minWidth={compact ? undefined : BAND_VALUE_CELLS} flexShrink={0}>
        <Text key={`csa-band-value-${name}`} size={valueSize} weight="semibold" tabular dimColor={used === null} color={usedTone(used)}>
          {used === null ? loading ? '…' : '—' : `${used}%`}
          {used !== null && quota && !compact && <Text size="footnote" weight="regular" dimColor>{' used'}</Text>}
        </Text>
      </Box>
      {detail && <Text size="footnote" weight="regular" dimColor tabular>{detail}</Text>}
    </Box>
  )
  const quotaMeter = (name: string, gauge: Gauge | null) => (
    <Box width={weekInMeta ? undefined : '50%'} flexShrink={0}>
      {meter(name, percentUsed(gauge?.left ?? null),
        showResets && gauge?.reset ? gauge.reset === 'refreshing' ? gauge.reset : `resets in ${gauge.reset}` : null,
        quotaLoading, true)}
    </Box>
  )
  const cacheDetails = m.cache && [
    columns >= BAND_COLUMNS.turn ? `turn ${m.cache.turn}` : null,
    m.cache.idle && columns >= BAND_COLUMNS.idle ? `idle ${m.cache.idle}` : null,
  ].filter(Boolean).join(' · ')
  const hit = m.cache?.hit ?? null
  const cold = m.cache?.isCold ?? false
  // The cache has no track: its figures start where the tracks start, on one baseline.
  const cache = (
    <Box key="csa-band-cache" flexDirection="row" alignItems="center" columnGap="xs" flexShrink={1} minWidth={0}>
      {label('Cache')}
      <Text size={compact ? 'footnote' : undefined} tabular wrap="truncate-end">
        {hit !== null && <Text weight="semibold" color={hit < 50 ? 'warning' : undefined}>{`${hit}% hit`}</Text>}
        {hit !== null && (cold || cacheDetails) && ' '}
        {cold && <Text size="footnote" weight="regular" color="warning">{'cold'}</Text>}
        {cold && cacheDetails && ' '}
        {cacheDetails && <Text size="footnote" weight="regular" dimColor>{hit === null && !cold ? cacheDetails : `· ${cacheDetails}`}</Text>}
        {hit === null && !cold && !cacheDetails && <Text size="footnote" weight="regular" dimColor>{'—'}</Text>}
      </Text>
    </Box>
  )
  const agentCount = m.agents ? (
    <Text key="csa-band-agent-count" color="warning" weight="bold" tabular>{`${m.agents}`}</Text>
  ) : null
  const agentPrefix = m.agents ? (compact ? 'Agents (' : '')
    : m.agents === null ? 'Subagents …' : compact ? 'Agents (0)' : 'No subagents running'
  const agentSuffix = m.agents ? (compact ? ')' : ` subagent${m.agents === 1 ? '' : 's'} running`) : ''
  const actions = (
    <Box key="csa-band-actions" flexDirection="row" alignItems="center" columnGap="xs" flexShrink={0}>
      <Button key="csa-agents" dimColor={!m.agents} onPress={press.agents}>
        {agentPrefix}{agentCount}{agentSuffix}
      </Button>
      <Button key="csa-quota" label="Usage" onPress={press.usage} />
      {m.csaMissing && columns >= BAND_COLUMNS.resets && <Text size="footnote" dimColor>{'csa not available'}</Text>}
    </Box>
  )
  // Where both halves fit their meta column, the session figures start on the 50% line above
  // "Week" and the cost button keeps the right edge with the buttons below.
  const sessionText = m.session && columns >= BAND_COLUMNS.age
    ? columns >= BAND_COLUMNS.prompts ? `${m.session.age} · ${m.session.prompts} prompt${m.session.prompts === 1 ? '' : 's'}` : m.session.age
    : null
  const session = (
    <Box key="csa-band-session" flexDirection="row" alignItems="center" justifyContent={sessionText ? 'space-between' : 'flex-end'}
      columnGap="xs" flexShrink={1} minWidth={0} width={showResets ? '50%' : undefined}>
      {sessionText && <Text size="footnote" weight="regular" dimColor tabular wrap="truncate-end">{sessionText}</Text>}
      <Button key="csa-cost" label={m.cost === null ? 'Spend' : usd(m.cost)} onPress={press.cost} />
    </Box>
  )
  // The host card leaves about 9 px (125%) more below the band than above it, so the band's own
  // padding goes on top to centre the rows in the card.
  return (
    <Box key="csa-band" flexDirection="column" width="100%" rowGap="sm" paddingTop="sm">
      <Box key="csa-band-context-row" flexDirection="row" width="100%" alignItems="center" justifyContent="space-between"
        columnGap={showResets ? undefined : 'xs'}>
        <Box flexShrink={0} width={showResets ? '50%' : undefined}>
          {meter('Context', m.context.percent,
            compact ? m.context.tokens?.replace(' / ', '/') ?? null : m.context.tokens, m.session === null)}
        </Box>
        {session}
      </Box>
      <Box key="csa-band-quota-row" flexDirection="row" width="100%" alignItems="center" columnGap={weekInMeta ? 'xs' : undefined}>
        {quotaMeter('5h', m.five)}
        {quotaMeter('Week', m.week)}
      </Box>
      <Box key="csa-band-activity-row" flexDirection="row" width="100%" alignItems="center" justifyContent="space-between" columnGap="xs">
        {cache}
        {actions}
      </Box>
    </Box>
  )
}

const KIND_TEXT = { api_estimate: 'API estimate', billed: 'billed' } as const

export const spendPane = (ui: Ui, cost: CostSummary, jobs: 'reading' | 'missing' | 'ready') => {
  const { Box, Text } = ui
  return (
    <Box key="csa-spend-body" flexDirection="column" rowGap="lg">
      <Box flexDirection="column" rowGap="xs">
        <Text size="footnote" dimColor>{'This chat, all models'}</Text>
        <Text size="heading" weight="semibold" tabular>{cost.total === null ? 'No spend data' : usd(cost.total)}</Text>
        {jobs !== 'ready' && <Text size="footnote" dimColor>{jobs === 'reading' ? 'Reading csa jobs…' : 'csa job costs unavailable'}</Text>}
      </Box>
      {cost.models.length > 0 && (
        <Box flexDirection="column" rowGap="sm">
          <Text size="footnote" dimColor>{'By model'}</Text>
          {cost.models.map(entry => {
            const amounts = entry.amounts.map(amount => `${usd(amount.usd)} ${KIND_TEXT[amount.kind]}`).join(' + ')
            const sources = [
              entry.missingJobs && `${entry.missingJobs} csa job${entry.missingJobs === 1 ? '' : 's'}`,
              entry.missingAgents && `${entry.missingAgents} native agent${entry.missingAgents === 1 ? '' : 's'}`,
            ].filter(Boolean).join(' and ')
            const missing = sources && `${sources} without cost data`
            return (
              <Box key={`cost-${entry.model}`} flexDirection="column">
                <Box flexDirection="row" alignItems="center" justifyContent="space-between" columnGap="sm">
                  <Text wrap="truncate-end">{entry.model}</Text>
                  <Box flexShrink={0}>
                    <Text size="footnote" tabular dimColor={!amounts}>{amounts || missing}</Text>
                  </Box>
                </Box>
                {amounts && missing && (
                  <Box paddingLeft="sm">
                    <Text size="footnote" dimColor>{missing}</Text>
                  </Box>
                )}
              </Box>
            )
          })}
        </Box>
      )}
      <Text size="footnote" dimColor wrap="wrap">{'Subscription use is included. API estimates are for reference.'}</Text>
    </Box>
  )
}

// ---------------------------------------------------------------------------------------------
// The Usage pane.

export type SessionFacts = {
  lines: string[]
  git: string | null
}

const gaugeCell = (ui: Ui, key: string, label: string, g: Gauge | null, muted: boolean) => {
  const { Box, Svg, Text } = ui
  if (g === null) return <Box key={key} width="30%" flexShrink={0}><Text dimColor>{'—'}</Text></Box>
  const used = percentUsed(g.left)
  const tone = muted ? undefined : usedTone(used)
  return (
    <Box key={key} width="30%" flexShrink={0} flexDirection="column">
      <Box flexDirection="row" alignItems="center" columnGap="xs">
        <Svg source={bar(used, PANE_GAUGE_PX, muted)} alt={`${label} ${used === null ? 'unknown' : `${used}% used`}`} width={PANE_GAUGE_PX} height={6} />
        <Text tabular color={tone} weight={tone ? 'semibold' : undefined} dimColor={used === null || (muted && !tone)}>{used === null ? '—' : `${used}%`}</Text>
      </Box>
      <Text size="footnote" dimColor tabular>{g.reset === null ? ' ' : g.reset === 'refreshing' ? 'refreshing' : `resets ${g.reset}`}</Text>
    </Box>
  )
}

const quotaRow = (ui: Ui, row: QuotaRow, muted: boolean) => {
  const { Box, Text } = ui
  return (
    <Box key={`quota-${row.key}`} flexDirection="row" alignItems="flex-start">
      <Box width="40%" flexShrink={0} flexDirection="column" paddingLeft={row.nested ? 'md' : undefined}>
        <Box flexDirection="row" columnGap="xs">
          <Text dimColor={muted || row.nested} wrap="truncate-end">{row.name}</Text>
          {row.plan && <Text size="footnote" dimColor>{row.plan}</Text>}
        </Box>
        {row.note && <Text size="footnote" dimColor={!row.noteTone} color={row.noteTone}>{row.note}</Text>}
      </Box>
      {gaugeCell(ui, `${row.key}-5h`, '5-hour', row.five, muted)}
      {gaugeCell(ui, `${row.key}-wk`, 'Weekly', row.week, muted)}
    </Box>
  )
}

const sectionHeader = (ui: Ui, title: string, muted: boolean) => {
  const { Box, Text } = ui
  return (
    <Box flexDirection="row" alignItems="flex-end">
      <Box width="40%" flexShrink={0}><Text size={muted ? 'footnote' : undefined} weight="semibold" dimColor={muted}>{title}</Text></Box>
      {['5-hour used', 'Weekly used'].map(column => <Box key={column} width="30%" flexShrink={0}><Text size="footnote" dimColor>{column}</Text></Box>)}
    </Box>
  )
}

const usageSpendRow = (ui: Ui, row: SpendRow, muted: boolean) => {
  const { Box, Svg, Text } = ui
  const dim = muted || row.secondary
  return (
    <Box key={`spend-${row.key}`} flexDirection="row" alignItems="center">
      <Box width="40%" flexShrink={0}><Text dimColor={dim} wrap="truncate-end">{row.label}</Text></Box>
      <Box flexDirection="row" alignItems="center" columnGap="xs" flexShrink={1}>
        <Svg source={spendBar(row.used, row.cap, PANE_GAUGE_PX)} alt={`${row.label} ${row.detail}`} width={PANE_GAUGE_PX} height={6} />
        <Text tabular dimColor={dim && !row.isOver} color={row.isOver ? 'error' : undefined}
          weight={row.isOver ? 'semibold' : undefined}>{row.detail}</Text>
      </Box>
    </Box>
  )
}

export const usagePane = (ui: Ui, m: {
  sections: QuotaSection[]
  tightest: Tightest | null
  csaState: 'ready' | 'reading' | 'missing'
  updated: string | null
  isRefreshing: boolean
  refreshFailed: boolean
  session: SessionFacts | null
}, refresh: Press) => {
  const { Box, Button, Text } = ui
  return (
    <Box flexDirection="column" rowGap="lg">
      <Box flexDirection="column" rowGap="xs">
        <Box flexDirection="row" justifyContent="space-between" alignItems="center" columnGap="sm">
          <Text size="footnote" dimColor>{'Closest to limit'}</Text>
          <Box flexDirection="row" alignItems="center" columnGap="sm">
            {m.updated && <Text size="footnote" dimColor tabular>{m.updated}</Text>}
            {m.isRefreshing
              ? <Text size="footnote" dimColor>{'Refreshing…'}</Text>
              : <Button key="csa-refresh-usage" label="Refresh" onPress={refresh} />}
          </Box>
        </Box>
        {m.tightest ? (
          <Box flexDirection="column">
            <Box flexDirection="row" columnGap="sm" alignItems="flex-end" flexWrap="wrap">
              <Text size="heading" weight="semibold" tabular color={usedTone(percentUsed(m.tightest.left))}>{`${100 - m.tightest.left}% used`}</Text>
              <Text>{`${m.tightest.name} · ${m.tightest.window}`}</Text>
              {m.tightest.reset && m.tightest.reset !== 'refreshing' && <Text dimColor>{`resets ${m.tightest.reset}`}</Text>}
            </Box>
          </Box>
        ) : <Text dimColor>{'No quota figures yet'}</Text>}
        {m.csaState === 'missing' && <Text dimColor>{'csa not available'}</Text>}
        {m.refreshFailed && m.csaState !== 'missing' && <Text color="warning">{'Usage refresh failed'}</Text>}
      </Box>
      {m.sections.map(section => (
        <Box key={`section-${section.key}`} flexDirection="column" rowGap="sm">
          {section.items.some(item => item.kind === 'row')
            ? sectionHeader(ui, section.title, section.muted)
            : <Text weight="semibold" dimColor={section.muted}>{section.title}</Text>}
          {section.items.map(item => item.kind === 'row' ? quotaRow(ui, item, section.muted) : usageSpendRow(ui, item, section.muted))}
        </Box>
      ))}
      {m.session && (
        <Box flexDirection="column" rowGap="xs">
          <Text weight="semibold">{'This session'}</Text>
          {m.session.git && <Text dimColor>{m.session.git}</Text>}
          {m.session.lines.map(line => <Text key={`session-${line}`} dimColor>{line}</Text>)}
        </Box>
      )}
    </Box>
  )
}

// ---------------------------------------------------------------------------------------------
// The Agents pane.

export type WorkflowGroup = { runId: string; active: { id: string; name: string; meta: string }[]; summary: string }

const agentRow = (ui: Ui, row: AgentRow, open: (row: AgentRow) => Press) => {
  const { Box, Button, Text } = ui
  const title = <Text weight="medium" wrap="wrap" maxLines={2}>{row.title}</Text>
  return (
    <Box key={row.key} flexDirection="column" width="100%" hover={{ backgroundColor: 'subtle' }}>
      <Box flexDirection="row" justifyContent="space-between" alignItems="flex-start" columnGap="sm">
        <Box flexDirection="column" flexGrow={1} flexShrink={1} minWidth={0}>
          {row.open ? (
            <Button key={`csa-open-${row.key}`} plain onPress={open(row)}>{title}</Button>
          ) : title}
        </Box>
        <Box flexShrink={0}>
          <Text size="footnote" tabular color={row.tone} dimColor={!row.tone}>{row.status}</Text>
        </Box>
      </Box>
      <Text size="footnote" dimColor wrap="truncate-end">{row.meta}</Text>
      {row.line && <Text size="footnote" wrap="wrap" maxLines={2}>{row.line}</Text>}
    </Box>
  )
}

export const agentsPane = (ui: Ui, m: {
  showAll: boolean
  running: AgentRow[]
  finished: AgentRow[]
  workflows: WorkflowGroup[]
  showFinished: boolean
  notice: string | null
  csaState: 'ready' | 'reading' | 'missing'
}, press: { scope: (all: boolean) => Press; open: (row: AgentRow) => Press; finished: Press }) => {
  const { Box, Button, Text } = ui
  const finished = m.showFinished ? m.finished : m.finished.slice(0, ROW_LIMIT)
  const runningCount = m.running.length + m.workflows.reduce((n, run) => n + run.active.length, 0)
  const empty = runningCount === 0 && m.finished.length === 0
  return (
    <Box flexDirection="column" rowGap="lg">
      <Box flexDirection="row" columnGap="xs" alignItems="center">
        <Button key="csa-scope-session" label="This session" variant={m.showAll ? undefined : 'primary'} onPress={press.scope(false)} />
        <Button key="csa-scope-all" label="All" variant={m.showAll ? 'primary' : undefined} onPress={press.scope(true)} />
      </Box>
      {m.notice && <Text color="warning" wrap="wrap">{m.notice}</Text>}
      <Box flexDirection="column" rowGap="md">
        <Text weight="semibold">{`Running · ${runningCount}`}</Text>
        {runningCount === 0 && <Text dimColor>{m.showAll ? 'Nothing running' : 'Nothing running in this session'}</Text>}
        {m.running.map(row => agentRow(ui, row, press.open))}
        {m.workflows.map(run => (
          <Box key={`workflow-${run.runId}`} flexDirection="column" rowGap="sm">
            <Box flexDirection="row" columnGap="sm">
              <Text weight="medium">{`Workflow · ${run.active.length} active`}</Text>
              <Text size="footnote" dimColor>{run.summary}</Text>
            </Box>
            {run.active.map(agent => (
              <Box key={`workflow-agent-${agent.id}`} flexDirection="column" paddingLeft="md">
                <Text wrap="wrap" maxLines={2}>{agent.name}</Text>
                <Text size="footnote" dimColor>{agent.meta}</Text>
              </Box>
            ))}
          </Box>
        ))}
      </Box>
      {m.finished.length > 0 && (
        <Box flexDirection="column" rowGap="md">
          <Text weight="semibold">{`Finished · ${m.finished.length}`}</Text>
          {finished.map(row => agentRow(ui, row, press.open))}
          {m.finished.length > ROW_LIMIT && (
            <Box flexDirection="row">
              <Button key="csa-finished" plain dimColor label={m.showFinished ? 'Show fewer' : `Show all ${m.finished.length}`} onPress={press.finished} />
            </Box>
          )}
        </Box>
      )}
      {m.csaState !== 'ready' && <Text dimColor>{m.csaState === 'reading' ? 'Reading csa jobs…' : 'csa not available'}</Text>}
      {empty && m.csaState === 'ready' && <Text dimColor>{'No agents or jobs'}</Text>}
    </Box>
  )
}

export type DetailModel = {
  title: string
  loading: boolean
  data: { meta: string; now: string | null; message: string | null; tools: string[]; lastNote: string | null; lastMessage: string | null } | null
}

const block = (ui: Ui, label: string, body: (string | null)[], key: string) => {
  const { Box, Text } = ui
  return (
    <Box key={key} flexDirection="column" rowGap="xs">
      <Text size="footnote" dimColor>{label}</Text>
      {body.filter((line): line is string => Boolean(line)).map((line, i) => <Text key={`${key}-${i}`} wrap="wrap" maxLines={12}>{line}</Text>)}
    </Box>
  )
}

export const detailPane = (ui: Ui, m: DetailModel, press: { back: Press; refresh: Press }) => {
  const { Box, Button, Text } = ui
  return (
    <Box flexDirection="column" rowGap="lg">
      <Box flexDirection="row" columnGap="sm" alignItems="center">
        <Button key="csa-back" label="‹ Agents" onPress={press.back} />
        {m.loading ? <Text dimColor>{'Reading job details…'}</Text> : <Button key="csa-refresh-job" dimColor label="Refresh" onPress={press.refresh} />}
      </Box>
      <Box flexDirection="column" rowGap="xs">
        <Text size="heading" weight="semibold" wrap="wrap" maxLines={2}>{m.title}</Text>
        {m.data && <Text size="footnote" dimColor>{m.data.meta}</Text>}
      </Box>
      {!m.loading && m.data === null && <Text dimColor>{'Job details unavailable'}</Text>}
      {m.data && block(ui, 'Now', [m.data.now, m.data.message !== m.data.now ? m.data.message : null], 'detail-now')}
      {m.data && (
        <Box flexDirection="column" rowGap="xs">
          <Text size="footnote" dimColor>{'Recent tool calls'}</Text>
          {m.data.tools.length === 0 && <Text dimColor>{'No tool calls yet'}</Text>}
          {m.data.tools.map((line, i) => <Text key={`tool-${i}`} wrap="truncate-end">{line}</Text>)}
        </Box>
      )}
      {m.data?.lastNote && block(ui, 'Latest note', [m.data.lastNote], 'detail-note')}
      {m.data?.lastMessage && block(ui, 'Latest output', [m.data.lastMessage], 'detail-output')}
    </Box>
  )
}
