// What the band and the panes draw, from view models built in data.ts. No state is read here:
// register.tsx gathers it and passes the presses in.
import type { Color, Elements, RenderChildren } from 'claude-code'

import type { JobControlVerb, LiveItem } from '../../types'
import type { AgentRow, CostSummary, Gauge, QuotaRow, QuotaSection, RowResult, SpendRow, Tightest } from './data'
import { bar, detailStatus, jobControls, percentUsed, spendBar, usd, usedTone } from './data'

type Ui = Elements['desktop']
type Press = () => void | Promise<unknown>

// One spacing scale for every view: `xs` inside a cluster, `sm` between lines of one row, `md`
// between rows, `lg` between sections. The Usage pane keeps its bars aligned by column.
const PANE_GAUGE_PX = 56

// The band: context and session, quota windows, then activity and actions.

export type BandModel = {
  context: { percent: number | null; tokens: string | null }
  cache: { hit: number | null; turn: string; idle: string | null; isCold: boolean } | null
  five: Gauge | null
  week: Gauge | null
  agents: number | null
  unknown: number
  session: { age: string; prompts: number } | null
  cost: number | null
  csaMissing: boolean
  // The session jobs behind `agents` are stale (their last read failed, or no good read is
  // recent): the count is the last known one, marked Updating…, and a zero never reads as none.
  agentsStale: boolean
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
    : m.agents === null || m.agentsStale ? 'Subagents …' : m.unknown ? 'Agents' : compact ? 'Agents (0)' : 'No subagents running'
  const agentSuffix = m.agents ? (compact ? ')' : ` subagent${m.agents === 1 ? '' : 's'} running`) : ''
  const actions = (
    <Box key="csa-band-actions" flexDirection="row" alignItems="center" columnGap="xs" flexShrink={0}>
      <Button key="csa-agents" dimColor={!m.agents} onPress={press.agents}>
        {agentPrefix}{agentCount}{agentSuffix}
        {m.unknown > 0 && <Text color="warning" tabular>{` · ${m.unknown} unknown`}</Text>}
      </Button>
      {m.agentsStale && <Text size="footnote" dimColor>{'Updating…'}</Text>}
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

// The Agents pane: one card per piece of work, as the app's own background-task list draws them.
//
// Tiers, by weight and colour more than size: the model and effort lead in the band's amber
// (`warning`, the running count's colour), the title is medium and primary, the live line is
// primary footnote after a status dot, and runtime, account, age and outcome are muted footnote.
// A card is one step lighter than the pane and lifts one more step, with the selection outline,
// under the pointer. The theme has no surface token, so the steps are a neutral grey at low
// alpha: a few percent lighter on the dark theme and a few percent darker on the light one.
const CARD = 'rgba(128,128,128,0.10)'
const CARD_HOVER = 'rgba(128,128,128,0.18)'
const CARD_OUTLINE = 'suggestion'
const FINISHED_PAGE = 10
// A finished row's status word, in the theme's own colours: done green, a failure or a usage limit
// red. A cancel is neither error nor success, so it takes a calm blue, which stays apart from both
// for red-green colour blindness too, where grey would read as the dimmed meta beside it. For grey
// instead, set CANCELLED to undefined. A paused job is not finished: it waits to be resumed, so it
// takes the amber (`warning`) of a running job waiting on the person, apart from every ending.
const CANCELLED: Color | undefined = 'suggestion'
const RESULT_TONE: Record<RowResult, Color | undefined> = { done: 'success', failed: 'error', limit: 'error', cancelled: CANCELLED, paused: 'warning' }

export type WorkflowGroup = { runId: string; active: { id: string; name: string; model: string; age: string }[]; summary: string }

// A row's meta reads "<model and effort> · <where>[ · <took>]": the model is the part before
// the first separator, which no model name contains.
export const splitMeta = (meta: string) => {
  const at = meta.indexOf(' · ')
  return at === -1 ? { model: meta, rest: null } : { model: meta.slice(0, at), rest: meta.slice(at + 3) }
}

const card = (ui: Ui, key: string, children: RenderChildren[]) => {
  const { Box } = ui
  return (
    <Box key={key} flexDirection="row" width="100%" alignItems="flex-start" columnGap="sm" paddingX="sm" paddingY="xs"
      backgroundColor={CARD} borderStyle="round" borderColor={CARD}
      hover={{ backgroundColor: CARD_HOVER, borderColor: CARD_OUTLINE }}>
      {children}
    </Box>
  )
}

// Every line of a card opens it, so a press lands wherever the card is pressed; the first line
// keeps the row's own key. A Button holds only Text, so each line is its own. Amber belongs to
// the model here: of the running states only the one that waits on the person takes it, and a
// finished row's status takes its result's colour (RESULT_TONE).
const agentCard = (ui: Ui, row: AgentRow, open: (row: AgentRow) => Press) => {
  const { Box, Button, Text } = ui
  const { model, rest } = splitMeta(row.meta)
  const press = row.open ? open(row) : null
  const live = row.line !== null
  const tone = row.result ? RESULT_TONE[row.result] : row.tone
  const line = (key: string, body: RenderChildren) => press
    ? <Button key={key} plain onPress={press}>{body}</Button>
    : body
  const head = (
    <Text wrap="wrap" maxLines={2}>
      <Text color="warning" weight="semibold">{model}</Text>
      <Text weight="medium">{`  ${row.title}`}</Text>
      {press && <Text dimColor>{' ›'}</Text>}
    </Text>
  )
  return card(ui, `csa-card-${row.key}`, [
    <Box key="body" flexDirection="column" flexGrow={1} flexShrink={1} minWidth={0}>
      {line(`csa-open-${row.key}`, head)}
      {rest && line(`csa-open-${row.key}-meta`, <Text size="footnote" dimColor wrap="truncate-end">{rest}</Text>)}
      {row.continuation && line(`csa-open-${row.key}-continued`, <Text size="footnote" dimColor wrap="truncate-end">{row.continuation}</Text>)}
      {live && line(`csa-open-${row.key}-now`, (
        <Text size="footnote" wrap="wrap" maxLines={2}>
          <Text color={row.tone === 'warning' ? 'warning' : 'success'}>{'● '}</Text>
          {row.line}
        </Text>
      ))}
    </Box>,
    <Box key="status" flexShrink={0}>
      <Text size="footnote" tabular color={tone} dimColor={!tone}>
        {row.status}
      </Text>
    </Box>,
  ])
}

const workflowCard = (ui: Ui, run: WorkflowGroup) => {
  const { Box, Text } = ui
  return card(ui, `csa-workflow-${run.runId}`, [
    <Box key="body" flexDirection="column" flexGrow={1} flexShrink={1} minWidth={0} rowGap="xs">
      <Box flexDirection="row" justifyContent="space-between" columnGap="sm">
        <Text weight="medium">{`Workflow · ${run.active.length} active`}</Text>
        <Text size="footnote" dimColor tabular>{run.summary}</Text>
      </Box>
      {run.active.map(agent => (
        <Box key={`workflow-agent-${agent.id}`} flexDirection="row" justifyContent="space-between" alignItems="flex-start" columnGap="sm">
          <Text wrap="wrap" maxLines={2}>
            <Text color="warning" weight="semibold">{agent.model}</Text>
            {`  ${agent.name}`}
          </Text>
          <Box flexShrink={0}><Text size="footnote" dimColor tabular>{agent.age}</Text></Box>
        </Box>
      ))}
    </Box>,
  ])
}

const sectionTitle = (ui: Ui, title: string, count: number) => {
  const { Text } = ui
  return <Text size="footnote" weight="semibold" dimColor tabular>{`${title} ${count}`}</Text>
}

export const agentsPane = (ui: Ui, m: {
  showAll: boolean
  running: AgentRow[]
  unknown: AgentRow[]
  finished: AgentRow[]
  workflows: WorkflowGroup[]
  // 0: Finished is one line; else how many of its newest rows show.
  finishedShown: number
  notice: string | null
  csaState: 'ready' | 'reading' | 'missing'
  // An older list is shown while a fresh read runs.
  isUpdating: boolean
}, press: { scope: (all: boolean) => Press; open: (row: AgentRow) => Press; finished: (shown: number) => Press }) => {
  const { Box, Button, Text } = ui
  const runningCount = m.running.length + m.workflows.reduce((n, run) => n + run.active.length, 0)
  const empty = runningCount === 0 && m.unknown.length === 0 && m.finished.length === 0
  const count = (result: RowResult) => m.finished.filter(row => row.result === result).length
  const tallies = ([['failed', 'failed'], ['limit', 'hit usage limit'], ['cancelled', 'cancelled']] as const)
    .map(([result, words]) => ({ result, n: count(result), words }))
    .filter(tally => tally.n > 0)
  const shown = m.finished.slice(0, m.finishedShown)
  const more = Math.min(FINISHED_PAGE, m.finished.length - shown.length)
  return (
    <Box flexDirection="column" rowGap="lg">
      <Box flexDirection="row" columnGap="xs" alignItems="center">
        <Button key="csa-scope-session" label="This session" variant={m.showAll ? undefined : 'primary'} onPress={press.scope(false)} />
        <Button key="csa-scope-all" label="All" variant={m.showAll ? 'primary' : undefined} onPress={press.scope(true)} />
        {m.isUpdating && m.csaState === 'ready' && <Text size="footnote" dimColor>{'Updating…'}</Text>}
      </Box>
      {m.notice && <Text color="warning" wrap="wrap">{m.notice}</Text>}
      <Box flexDirection="column" rowGap="sm">
        {sectionTitle(ui, 'Running', runningCount)}
        {runningCount === 0 && m.unknown.length === 0 && <Text dimColor>{m.showAll ? 'Nothing running' : 'Nothing running in this session'}</Text>}
        {m.running.map(row => agentCard(ui, row, press.open))}
        {m.workflows.map(run => workflowCard(ui, run))}
      </Box>
      {m.unknown.length > 0 && (
        <Box flexDirection="column" rowGap="sm">
          {sectionTitle(ui, 'Status unknown', m.unknown.length)}
          {m.unknown.map(row => agentCard(ui, row, press.open))}
        </Box>
      )}
      {m.finished.length > 0 && (
        <Box flexDirection="column" rowGap="sm">
          <Box flexDirection="row">
            <Button key="csa-finished" plain onPress={press.finished(m.finishedShown ? 0 : FINISHED_PAGE)}>
              <Text size="footnote" weight="semibold" dimColor tabular>
                {`Finished ${m.finished.length}`}
                {tallies.flatMap(({ result, n, words }) => [
                  <Text key={`csa-tally-gap-${result}`} dimColor>{' · '}</Text>,
                  <Text key={`csa-tally-${result}`} color={RESULT_TONE[result]} dimColor={!RESULT_TONE[result]}>{`${n} ${words}`}</Text>,
                ])}
                <Text dimColor>{m.finishedShown ? ' ⌄' : ' ›'}</Text>
              </Text>
            </Button>
          </Box>
          {shown.map(row => agentCard(ui, row, press.open))}
          {m.finishedShown > 0 && more > 0 && (
            <Box flexDirection="row">
              <Button key="csa-finished-more" plain dimColor label={`Show ${more} more`} onPress={press.finished(m.finishedShown + FINISHED_PAGE)} />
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
  location: string | null
  jobId: string
  threadId?: string
  readOnly: boolean
  title: string
  // The row's model and effort, shown at once; the job's own report replaces it once read.
  model: string | null
  loading: boolean
  // The last read failed; `data`, if any, is from before it.
  failed: boolean
  data: { model: string | null; state: string; outcome: string | null; now: string | null; message: string | null; tools: string[]; lastNote: string | null; lastMessage: string | null } | null
  // The job's live feed, oldest first, while it runs and after; null before its first read.
  live: { items: (LiveItem & { n: number })[]; heartbeat: string | null; state: string; outcome: string | null; running: boolean; failed: boolean } | null
  // Only a job this session started offers controls; another session's never does.
  own: boolean
  // The control running now, if any; its button is replaced by this word while it runs.
  pending: JobControlVerb | null
  // A cancel was pressed and waits for its Yes.
  confirmCancel: boolean
  // The last control's failure, shown where it happened.
  controlError: string | null
}

// The newest live items the view draws; the rest stay kept for the next draw.
const LIVE_SHOWN = 40

// One live item. Thinking is the worker's own reasoning, set apart from what it does: italic and
// muted in a tinted block. Steps read as tool calls, messages as the worker's words, a note or a
// question to the manager leads with its kind, and run notices stay quiet.
const liveItem = (ui: Ui, item: LiveItem & { n: number }) => {
  const { Box, Text } = ui
  const key = `live-${item.n}`
  if (item.kind === 'thinking') {
    return (
      <Box key={key} flexDirection="column" paddingX="sm" paddingY="xs" backgroundColor={CARD} borderStyle="round" borderColor={CARD}>
        <Text size="footnote" italic dimColor wrap="wrap" maxLines={8}>{item.text}</Text>
      </Box>
    )
  }
  if (item.kind === 'step') return toolLine(ui, item.text.split('\n').map(line => line.trim()).filter(Boolean).join(' · '), key)
  if (item.kind === 'message') return <Text key={key} wrap="wrap" maxLines={10}>{item.text}</Text>
  if (item.kind === 'note' || item.kind === 'question') {
    return (
      <Text key={key} wrap="wrap" maxLines={8}>
        <Text color={item.kind === 'question' ? 'warning' : undefined} weight="semibold">{item.kind === 'question' ? 'Question  ' : 'Note  '}</Text>
        {item.text}
      </Text>
    )
  }
  return <Text key={key} size="footnote" dimColor wrap="truncate-end">{item.text}</Text>
}

const block = (ui: Ui, label: string, body: (string | null)[], key: string) => {
  const { Box, Text } = ui
  return (
    <Box key={key} flexDirection="column" rowGap="xs">
      <Text size="footnote" weight="semibold" dimColor>{label}</Text>
      {body.filter((line): line is string => Boolean(line)).map((line, i) => <Text key={`${key}-${i}`} wrap="wrap" maxLines={12}>{line}</Text>)}
    </Box>
  )
}

// A tool call reads "<tool> · <what it did> · (<status>) · <result>": the tool leads, the rest is
// quieter and cut at the line's end.
const toolLine = (ui: Ui, line: string, key: string) => {
  const { Text } = ui
  const at = line.indexOf(' · ')
  return (
    <Text key={key} size="footnote" wrap="truncate-end">
      <Text weight="medium">{at === -1 ? line : line.slice(0, at)}</Text>
      {at !== -1 && <Text dimColor>{line.slice(at)}</Text>}
    </Text>
  )
}

const CONTROL_PENDING = { pause: 'Pausing…', resume: 'Resuming…', cancel: 'Cancelling…' } as const

export const detailPane = (ui: Ui, m: DetailModel, press: {
  back: Press; refresh: Press; pause: Press; resume: Press; cancel: Press; confirmCancel: Press; dismissCancel: Press
}) => {
  const { Box, Button, Text } = ui
  const model = m.model ?? m.data?.model ?? null
  const { state, outcome } = detailStatus(m.data, m.live)
  const controls = m.own && !m.readOnly ? jobControls(state, outcome) : { pause: false, resume: false, cancel: false }
  const showControls = controls.pause || controls.resume || controls.cancel
  const isLive = state === 'running' || state === 'waiting'
  const heartbeat = m.live?.running ? m.live.heartbeat ?? m.data?.now ?? null : m.data?.now ?? null
  const now = m.data && [heartbeat, m.data.message !== heartbeat ? m.data.message : null].filter((line): line is string => Boolean(line))
  const live = m.live && m.live.items.length > 0 ? m.live : null
  return (
    <Box flexDirection="column" rowGap="lg">
      <Box flexDirection="row" columnGap="xs" alignItems="center">
        <Button key="csa-back" label="‹ Agents" onPress={press.back} />
        {m.loading ? <Text size="footnote" dimColor>{'Reading job details…'}</Text> : <Button key="csa-refresh-job" dimColor label="Refresh" onPress={press.refresh} />}
        {m.pending && <Text size="footnote" dimColor>{CONTROL_PENDING[m.pending]}</Text>}
        {!m.pending && !m.confirmCancel && controls.pause && <Button key="csa-pause-job" label="Pause" onPress={press.pause} />}
        {!m.pending && !m.confirmCancel && controls.resume && <Button key="csa-resume-job" label="Resume" onPress={press.resume} />}
        {!m.pending && !m.confirmCancel && controls.cancel && <Button key="csa-cancel-job" label="Cancel" onPress={press.cancel} />}
      </Box>
      {controls.cancel && m.confirmCancel && !m.pending && (
        <Box flexDirection="row" columnGap="xs" alignItems="center">
          <Text size="footnote" weight="semibold" color="warning">{'Cancel job?'}</Text>
          <Button key="csa-cancel-confirm" label="Yes" onPress={press.confirmCancel} />
          <Button key="csa-cancel-dismiss" label="No" onPress={press.dismissCancel} />
        </Box>
      )}
      {m.controlError && <Text color="warning" wrap="wrap">{m.controlError}</Text>}
      {showControls && <Text size="footnote" dimColor wrap="wrap">{"Pause keeps the agent's conversation so you can resume it. Cancel ends it."}</Text>}
      <Box flexDirection="column" rowGap="xs">
        <Text size="heading" weight="semibold" wrap="wrap" maxLines={2}>{m.title}</Text>
        {m.location && (
          <Text size="footnote" dimColor wrap="wrap">{m.location}{m.readOnly && ' · View only'}</Text>
        )}
        {m.readOnly && <Text size="footnote" dimColor wrap="wrap">{m.jobId}{m.threadId && ` · Thread ${m.threadId}`}</Text>}
        {(model || state) && (
          <Text>
            {model && <Text color="warning" weight="semibold">{model}</Text>}
            {model && state && <Text size="footnote" dimColor>{' · '}</Text>}
            {state && <Text size="footnote" dimColor>{state === 'stale' ? 'Status unknown' : state}</Text>}
          </Text>
        )}
      </Box>
      {!m.loading && m.data === null && <Text dimColor>{'Job details unavailable'}</Text>}
      {!m.loading && m.failed && m.data !== null && <Text size="footnote" dimColor>{"Couldn't refresh · showing the last details read"}</Text>}
      {now && now.length > 0 && (
        <Box key="detail-now" flexDirection="column" rowGap="xs">
          <Text size="footnote" weight="semibold" dimColor>{'Now'}</Text>
          {now.map((line, i) => (
            <Text key={`detail-now-${i}`} wrap="wrap" maxLines={12}>
              {i === 0 && isLive && <Text color={state === 'waiting' ? 'warning' : 'success'}>{'● '}</Text>}
              {line}
            </Text>
          ))}
        </Box>
      )}
      {live && (
        <Box key="detail-live" flexDirection="column" rowGap="sm">
          <Text size="footnote" weight="semibold" dimColor>{'Activity · newest first'}</Text>
          {m.live?.failed && <Text size="footnote" dimColor>{"Couldn't read the latest activity · trying again"}</Text>}
          {live.items.slice(-LIVE_SHOWN).reverse().map(item => liveItem(ui, item))}
        </Box>
      )}
      {m.data && !live && (!m.readOnly || m.data.tools.length > 0) && (
        <Box flexDirection="column" rowGap="xs">
          <Text size="footnote" weight="semibold" dimColor>{'Recent tool calls'}</Text>
          {m.data.tools.length === 0 && <Text size="footnote" dimColor>{'No tool calls yet'}</Text>}
          {m.data.tools.map((line, i) => toolLine(ui, line, `tool-${i}`))}
        </Box>
      )}
      {m.data?.lastNote && block(ui, 'Latest note', [m.data.lastNote], 'detail-note')}
      {m.data?.lastMessage && block(ui, 'Latest output', [m.data.lastMessage], 'detail-output')}
    </Box>
  )
}
