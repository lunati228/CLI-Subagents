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
  agents: number
  session: { age: string; prompts: number }
  cost: number | null
  csaMissing: boolean
}

// bodyColumns counts the space available to the band. Cutoffs are in those cells so resizing
// and opening a docked pane use the same layout. See the band-v3 preview for the calibration.
const BAND_COLUMNS = { resets: 58, prompts: 46, turn: 42, idle: 39, fullTracks: 38, compact: 35, age: 30, cache: 25 }
const BAND_TRACKS = [[BAND_COLUMNS.fullTracks, 96], [34, 80], [30, 64], [26, 48], [22, 32]] as const

export const band = (ui: Ui, columns: number, m: BandModel, press: { agents: Press; usage: Press; cost: Press }) => {
  const { Box, Button, Svg, Text } = ui
  const barPx = BAND_TRACKS.find(([minimum]) => columns >= minimum)?.[1] ?? 20
  const compact = columns < BAND_COLUMNS.compact
  const agents = columns < BAND_COLUMNS.turn ? `Agents (${m.agents})`
    : m.agents === 0 ? 'No subagents running' : `${m.agents} subagent${m.agents === 1 ? '' : 's'} running`
  const meter = (label: string, used: number | null, detail: string | null, quota = false) => (
    <Box key={`csa-band-${label}`} flexDirection="row" alignItems="center" columnGap="xs" flexShrink={0}>
      <Box width={compact ? 3 : quota && columns < BAND_COLUMNS.turn ? 4 : 5} flexShrink={0}>
        <Text size="footnote" dimColor wrap="truncate-end">{label}</Text>
      </Box>
      <Svg source={bar(used, barPx)} alt={used === null ? `${label} unavailable` : `${label} ${used}% used`} width={barPx} height={6} />
      <Text size={compact ? 'footnote' : undefined} tabular color={usedTone(used)}>
        {used === null ? '—' : `${used}%${quota && columns >= BAND_COLUMNS.turn ? ' used' : ''}`}
      </Text>
      {detail && <Text size="footnote" dimColor tabular>{detail}</Text>}
    </Box>
  )
  const quotaMeter = (label: string, gauge: Gauge | null) => gauge && (
    <Box width={m.five && m.week ? '50%' : '100%'} flexShrink={0}>
      {meter(label, percentUsed(gauge.left),
        columns >= BAND_COLUMNS.resets && gauge.reset
          ? gauge.reset === 'refreshing' ? gauge.reset : `${columns >= 72 ? 'resets in' : 'in'} ${gauge.reset}`
          : null, true)}
    </Box>
  )
  const cacheDetails = m.cache && [
    columns >= BAND_COLUMNS.turn ? `turn ${m.cache.turn}` : null,
    m.cache.idle && columns >= BAND_COLUMNS.idle ? `idle ${m.cache.idle}` : null,
  ].filter(Boolean).join(' · ')
  const cache = m.cache && columns >= BAND_COLUMNS.cache && (m.cache.hit !== null || cacheDetails || m.cache.isCold) && (
    <Box key="csa-band-cache" flexDirection="row" alignItems="center" columnGap="xs" flexShrink={1} minWidth={0}>
      <Text size="footnote" dimColor>{'Cache'}</Text>
      {m.cache.hit !== null && <Text size="footnote" tabular color={m.cache.hit < 50 ? 'warning' : undefined}>{`${m.cache.hit}% hit`}</Text>}
      {m.cache.isCold && <Text size="footnote" color="warning">{'cold'}</Text>}
      {cacheDetails && <Text size="footnote" dimColor tabular wrap="truncate-end">{m.cache.hit === null && !m.cache.isCold ? cacheDetails : `· ${cacheDetails}`}</Text>}
    </Box>
  )
  const actions = (
    <Box key="csa-band-actions" flexDirection="row" alignItems="center" columnGap="xs" flexShrink={0}>
      <Button key="csa-agents" dimColor={m.agents === 0} label={agents} onPress={press.agents} />
      <Button key="csa-quota" label="Usage" onPress={press.usage} />
      {m.csaMissing && columns >= BAND_COLUMNS.resets && <Text size="footnote" dimColor>{'csa not available'}</Text>}
    </Box>
  )
  const session = (
    <Box key="csa-band-session" flexDirection="row" alignItems="center" columnGap="xs" flexShrink={1} minWidth={0}>
      {columns >= BAND_COLUMNS.age && <Text size="footnote" dimColor tabular wrap="truncate-end">
        {columns >= BAND_COLUMNS.prompts ? `${m.session.age} · ${m.session.prompts} prompt${m.session.prompts === 1 ? '' : 's'}` : m.session.age}
      </Text>}
      <Button key="csa-cost" label={m.cost === null ? 'Spend' : usd(m.cost)} onPress={press.cost} />
    </Box>
  )
  return (
    <Box key="csa-band" flexDirection="column" width="100%" rowGap="xs">
      <Box key="csa-band-context-row" flexDirection="row" width="100%" alignItems="center" justifyContent="space-between" columnGap="xs">
        {meter(compact ? 'Ctx' : 'Context', m.context.percent,
          compact ? m.context.tokens?.replace(' / ', '/') ?? null : m.context.tokens)}
        {session}
      </Box>
      {(m.five || m.week) && (
        <Box key="csa-band-quota-row" flexDirection="row" width="100%" alignItems="center">
          {quotaMeter('5h', m.five)}
          {quotaMeter('Week', m.week)}
        </Box>
      )}
      <Box key="csa-band-activity-row" flexDirection="row" width="100%" alignItems="center" justifyContent={cache ? 'space-between' : 'flex-end'} columnGap="xs">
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

const gaugeCell = (ui: Ui, key: string, label: string, g: Gauge | null) => {
  const { Box, Svg, Text } = ui
  if (g === null) return <Box key={key} width="30%" flexShrink={0}><Text dimColor>{'—'}</Text></Box>
  const used = percentUsed(g.left)
  const tone = usedTone(used)
  return (
    <Box key={key} width="30%" flexShrink={0} flexDirection="column">
      <Box flexDirection="row" alignItems="center" columnGap="xs">
        <Svg source={bar(used, PANE_GAUGE_PX)} alt={`${label} ${used === null ? 'unknown' : `${used}% used`}`} width={PANE_GAUGE_PX} height={6} />
        <Text tabular color={tone} weight={tone ? 'semibold' : undefined} dimColor={used === null}>{used === null ? '—' : `${used}%`}</Text>
      </Box>
      <Text size="footnote" dimColor tabular>{g.reset === null ? ' ' : g.reset === 'refreshing' ? 'refreshing' : `resets ${g.reset}`}</Text>
    </Box>
  )
}

const quotaRow = (ui: Ui, row: QuotaRow) => {
  const { Box, Text } = ui
  return (
    <Box key={`quota-${row.key}`} flexDirection="row" alignItems="flex-start">
      <Box width="40%" flexShrink={0} flexDirection="column" paddingLeft={row.nested ? 'md' : undefined}>
        <Box flexDirection="row" columnGap="xs">
          <Text dimColor={row.nested} wrap="truncate-end">{row.name}</Text>
          {row.plan && <Text size="footnote" dimColor>{row.plan}</Text>}
        </Box>
        {row.note && <Text size="footnote" dimColor={!row.noteTone} color={row.noteTone}>{row.note}</Text>}
      </Box>
      {gaugeCell(ui, `${row.key}-5h`, '5-hour', row.five)}
      {gaugeCell(ui, `${row.key}-wk`, 'Weekly', row.week)}
    </Box>
  )
}

const sectionHeader = (ui: Ui, title: string, columns: string[]) => {
  const { Box, Text } = ui
  return (
    <Box flexDirection="row" alignItems="flex-end">
      <Box width="40%" flexShrink={0}><Text weight="semibold">{title}</Text></Box>
      {columns.map(column => <Box key={column} width="30%" flexShrink={0}><Text size="footnote" dimColor>{column}</Text></Box>)}
    </Box>
  )
}

export const usagePane = (ui: Ui, m: {
  sections: QuotaSection[] | null
  spend: SpendRow[]
  tightest: Tightest | null
  csaState: 'ready' | 'reading' | 'missing'
  updated: string | null
  isRefreshing: boolean
  session: SessionFacts | null
}, refresh: Press) => {
  const { Box, Button, Svg, Text } = ui
  const over = m.spend.filter(row => row.isOver)
  return (
    <Box flexDirection="column" rowGap="lg">
      <Box flexDirection="column" rowGap="xs">
        <Box flexDirection="row" justifyContent="space-between" alignItems="center" columnGap="sm">
          <Text size="footnote" dimColor>{'Closest to limit'}</Text>
          <Box flexDirection="row" alignItems="center" columnGap="sm">
            {m.updated && <Text size="footnote" dimColor tabular>{m.updated}</Text>}
            <Button key="csa-refresh-usage" dimColor label={m.isRefreshing ? 'Updating…' : 'Refresh'} onPress={refresh} />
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
        {over.map(row => <Text key={`over-${row.key}`} color="error">{`${row.label} is over its cap: ${row.detail}`}</Text>)}
        {m.csaState === 'missing' && <Text dimColor>{'csa not available'}</Text>}
      </Box>
      {(m.sections ?? []).map(section => (
        <Box key={`section-${section.key}`} flexDirection="column" rowGap="sm">
          {sectionHeader(ui, section.title, ['5-hour used', 'Weekly used'])}
          {section.items.map(item => item.kind === 'row' ? quotaRow(ui, item) : (
            <Box key={`heading-${item.key}`} flexDirection="row" columnGap="xs" alignItems="center">
              <Text>{item.name}</Text>
              {item.plan && <Text size="footnote" dimColor>{item.plan}</Text>}
              {item.note && <Text size="footnote" dimColor>{`· ${item.note}`}</Text>}
            </Box>
          ))}
        </Box>
      ))}
      {m.spend.length > 0 && (
        <Box flexDirection="column" rowGap="sm">
          <Text weight="semibold">{'Keys & spend'}</Text>
          {m.spend.map(row => (
            <Box key={`spend-${row.key}`} flexDirection="row" alignItems="center">
              <Box width="40%" flexShrink={0}><Text wrap="truncate-end">{row.label}</Text></Box>
              <Box flexDirection="row" alignItems="center" columnGap="xs" flexShrink={1}>
                <Svg source={spendBar(row.used, row.cap, PANE_GAUGE_PX)} alt={`${row.label} ${row.detail}`} width={PANE_GAUGE_PX} height={6} />
                <Text tabular color={row.isOver ? 'error' : undefined} weight={row.isOver ? 'semibold' : undefined}>{row.detail}</Text>
              </Box>
            </Box>
          ))}
        </Box>
      )}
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
