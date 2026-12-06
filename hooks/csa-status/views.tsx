// What the band and the panes draw, from view models built in data.ts. No state is read here:
// register.tsx gathers it and passes the presses in.
import type { Elements } from 'claude-code'

import type { AgentRow, CostSummary, Gauge, QuotaRow, QuotaSection, SpendRow, Tightest } from './data'
import { bar, leftTone, spendBar, usd } from './data'

type Ui = Elements['desktop']
type Press = () => void | Promise<unknown>

// One spacing scale for every view: `xs` inside a cluster, `sm` between lines of one row, `md`
// between rows, `lg` between sections. Bars are fixed widths so columns line up.
const BAND_CONTEXT_PX = 64
const BAND_LIMIT_PX = 48
const PANE_GAUGE_PX = 56
const ROW_LIMIT = 3

// ---------------------------------------------------------------------------------------------
// The band: one row above the prompt.

export type BandModel = {
  context: { percent: number | null; tokens: string | null }
  cache: { hit: number | null; turn: string | null; idle: string | null; isCold: boolean } | null
  five: { left: number | null; reset: string | null } | null
  weekLeft: number | null
  agents: number
  session: { age: string; prompts: number | null }
  cost: { total: number | null; isOpen: boolean }
  csaMissing: boolean
}

export const band = (ui: Ui, m: BandModel, press: { agents: Press; usage: Press; cost: Press }) => {
  const { Box, Button, Svg, Text } = ui
  const used = m.context.percent
  const agents = m.agents === 0 ? 'No subagents running' : `${m.agents} subagent${m.agents === 1 ? '' : 's'} running`
  return (
    <Box key="csa-band-row" flexDirection="row" justifyContent="space-between" alignItems="flex-start" columnGap="lg">
      <Box flexDirection="row" flexWrap="wrap" alignItems="center" columnGap="lg" rowGap="xs" flexGrow={1} flexShrink={1}>
        <Box flexDirection="row" alignItems="center" columnGap="xs">
          <Text dimColor>{'Context'}</Text>
          {used === null ? <Text dimColor>{'waiting for first response'}</Text> : (
            <Box flexDirection="row" alignItems="center" columnGap="xs">
              <Svg source={bar(used, BAND_CONTEXT_PX)} alt={`Context ${used}% used`} width={BAND_CONTEXT_PX} height={6} />
              <Text tabular color={used >= 95 ? 'error' : used >= 80 ? 'warning' : undefined}>{`${used}%`}</Text>
            </Box>
          )}
          {m.context.tokens && <Text dimColor tabular>{m.context.tokens}</Text>}
        </Box>
        {m.cache && (
          <Box flexDirection="row" alignItems="center" columnGap="xs">
            <Text dimColor>{'Cache'}</Text>
            {m.cache.hit !== null && <Text tabular color={m.cache.hit < 50 ? 'warning' : undefined}>{`${m.cache.hit}% hit`}</Text>}
            {m.cache.turn && <Text dimColor tabular>{`· turn ${m.cache.turn}`}</Text>}
            {m.cache.idle && (
              <Text tabular dimColor={!m.cache.isCold} color={m.cache.isCold ? 'warning' : undefined}>
                {m.cache.isCold ? `· cold, idle ${m.cache.idle}` : `· idle ${m.cache.idle}`}
              </Text>
            )}
          </Box>
        )}
        {m.five && (
          <Box flexDirection="row" alignItems="center" columnGap="xs">
            <Text dimColor>{'5h'}</Text>
            <Svg source={bar(m.five.left, BAND_LIMIT_PX, 'left')} alt={`5-hour limit ${m.five.left ?? 'unknown'}% left`} width={BAND_LIMIT_PX} height={6} />
            <Text tabular color={leftTone(m.five.left)}>{m.five.left === null ? '—' : `${m.five.left}% left`}</Text>
            {m.five.reset && <Text dimColor tabular>{`· resets ${m.five.reset}`}</Text>}
            {m.weekLeft !== null && <Text dimColor tabular color={leftTone(m.weekLeft)}>{`· week ${m.weekLeft}%`}</Text>}
          </Box>
        )}
        <Box flexDirection="row" alignItems="center" columnGap="sm">
          <Button key="csa-agents" label={agents} onPress={press.agents} />
          <Button key="csa-quota" label="Usage" onPress={press.usage} />
          {m.csaMissing && <Text dimColor>{'csa not available'}</Text>}
        </Box>
      </Box>
      <Box flexDirection="row" alignItems="center" columnGap="xs" flexShrink={0}>
        <Text dimColor tabular>{[m.session.age, m.session.prompts === null ? null : `${m.session.prompts} prompt${m.session.prompts === 1 ? '' : 's'}`].filter(Boolean).join(' · ')}</Text>
        {m.cost.total !== null && <Text dimColor>{'·'}</Text>}
        {m.cost.total !== null && (
          <Button key="csa-cost" plain label={`${usd(m.cost.total)} ${m.cost.isOpen ? '▴' : '▾'}`} onPress={press.cost} />
        )}
      </Box>
    </Box>
  )
}

const KIND_TEXT = { app: 'estimate', api_estimate: 'API estimate', billed: 'billed', none: 'no data' } as const

export const costCard = (ui: Ui, cost: CostSummary, close: Press) => {
  const { Box, Button, Text } = ui
  return (
    <Box key="csa-cost-card" flexDirection="column" rowGap="xs" borderStyle="round" borderDimColor paddingX="md" paddingY="sm" alignSelf="flex-end" minWidth={28}>
      <Box flexDirection="row" justifyContent="space-between" alignItems="center" columnGap="md">
        <Text weight="semibold">{'This chat, all models'}</Text>
        <Box flexDirection="row" alignItems="center" columnGap="sm">
          <Text weight="semibold" tabular>{cost.total === null ? 'no data' : usd(cost.total)}</Text>
          <Button key="csa-cost-close" role="dismiss" label="Close cost breakdown" onPress={close} />
        </Box>
      </Box>
      {cost.lines.map(line => (
        <Box key={`cost-${line.key}`} flexDirection="row" justifyContent="space-between" columnGap="md">
          <Box flexDirection="row" columnGap="xs" flexShrink={1}>
            <Text wrap="truncate-end">{line.model}</Text>
            <Text dimColor wrap="truncate-end">{line.where}</Text>
          </Box>
          <Box flexDirection="row" columnGap="xs" flexShrink={0}>
            <Text tabular dimColor={line.usd === null}>{line.usd === null ? '—' : usd(line.usd)}</Text>
            <Text size="footnote" dimColor={line.kind !== 'billed'}>{KIND_TEXT[line.kind]}</Text>
          </Box>
        </Box>
      ))}
      <Text size="footnote" dimColor wrap="wrap">
        {`${usd(cost.billed)} billed · ${usd(cost.estimated)} estimated at API list prices. Subscription and app figures are estimates, not charges.`}
      </Text>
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
  const tone = leftTone(g.left)
  return (
    <Box key={key} width="30%" flexShrink={0} flexDirection="column">
      <Box flexDirection="row" alignItems="center" columnGap="xs">
        <Svg source={bar(g.left, PANE_GAUGE_PX, 'left')} alt={`${label} ${g.left === null ? 'unknown' : `${g.left}% left`}`} width={PANE_GAUGE_PX} height={6} />
        <Text tabular color={tone} weight={tone ? 'semibold' : undefined} dimColor={g.left === null}>{g.left === null ? '—' : `${g.left}%`}</Text>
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
          <Text size="footnote" dimColor>{'Least left'}</Text>
          <Box flexDirection="row" alignItems="center" columnGap="sm">
            {m.updated && <Text size="footnote" dimColor tabular>{m.updated}</Text>}
            <Button key="csa-refresh-usage" dimColor label={m.isRefreshing ? 'Updating…' : 'Refresh'} onPress={refresh} />
          </Box>
        </Box>
        {m.tightest ? (
          <Box flexDirection="column">
            <Box flexDirection="row" columnGap="sm" alignItems="flex-end" flexWrap="wrap">
              <Text size="heading" weight="semibold" tabular color={leftTone(m.tightest.left)}>{`${m.tightest.left}% left`}</Text>
              <Text>{`${m.tightest.name} · ${m.tightest.window}`}</Text>
              {m.tightest.reset && m.tightest.reset !== 'refreshing' && <Text dimColor>{`resets ${m.tightest.reset}`}</Text>}
            </Box>
          </Box>
        ) : <Text dimColor>{'No quota figures yet'}</Text>}
        {over.map(row => <Text key={`over-${row.key}`} color="error">{`${row.label} is over its cap: ${row.detail}`}</Text>)}
        {m.csaState !== 'ready' && <Text dimColor>{m.csaState === 'reading' ? 'Reading csa usage…' : 'csa not available'}</Text>}
      </Box>
      {(m.sections ?? []).map(section => (
        <Box key={`section-${section.key}`} flexDirection="column" rowGap="sm">
          {sectionHeader(ui, section.title, ['5-hour', 'Weekly'])}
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
  return (
    <Box key={row.key} flexDirection="column" hover={{ backgroundColor: 'subtle' }}>
      <Box flexDirection="row" alignItems="center" columnGap="sm">
        <Box flexGrow={1} flexShrink={1}>
          <Text weight="medium" wrap="truncate-end">{row.title}</Text>
        </Box>
        <Text size="footnote" tabular color={row.tone} dimColor={!row.tone}>{row.status}</Text>
        {row.open && (
          <Button key={`csa-open-${row.key}`} dimColor label={row.open.kind === 'view' ? 'View' : 'Details'} onPress={open(row)} />
        )}
      </Box>
      <Text size="footnote" dimColor wrap="truncate-end">{row.meta}</Text>
      {row.line && <Text size="footnote" wrap="truncate-end">{row.line}</Text>}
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
              <Text weight="medium">{`Workflow ${run.runId} · ${run.active.length} active`}</Text>
              <Text size="footnote" dimColor>{run.summary}</Text>
            </Box>
            {run.active.map(agent => (
              <Box key={`workflow-agent-${agent.id}`} flexDirection="column" paddingLeft="md">
                <Text wrap="truncate-end">{agent.name}</Text>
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
        <Text size="heading" weight="semibold" wrap="wrap">{m.title}</Text>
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
