import {Badge} from '@astryxdesign/core/Badge';
import {Banner} from '@astryxdesign/core/Banner';
import {Card} from '@astryxdesign/core/Card';
import {EmptyState} from '@astryxdesign/core/EmptyState';
import {ProgressBar} from '@astryxdesign/core/ProgressBar';
import {StatusDot} from '@astryxdesign/core/StatusDot';
import {Timestamp} from '@astryxdesign/core/Timestamp';
import styles from './FlowTab.module.css';

import ColumnCards from './columnCards';
import ColumnCardLines from './columnCardLines';
import useFlowMetrics from './useFlowMetrics';

function CountCard({cardId, title, value, description}) {
  return (
    <Card id={cardId} className={`${styles.card} ${styles.countCard}`} padding={3}>
      <span className={styles.cardLabel}>{title}</span>
      <strong className={styles.count}>{value ?? '\u2014'}</strong>
      <small className={styles.cardHint}>{description}</small>
    </Card>
  );
}

function PendingScoring({cardId, value}) {
  return (
    <CountCard
      cardId={cardId}
      title="Pending scoring"
      value={value}
      description="Events waiting for deterministic detector scoring"
    />
  );
}

function Queue({cardId, value}) {
  return (
    <CountCard
      cardId={cardId}
      title="Queue"
      value={value}
      description={cardId === 'queue-1-card'
        ? 'Events awaiting a System 1 result'
        : 'Events awaiting reasoning'}
    />
  );
}

function severityVariant(value = '') {
  const normalized = value.toLowerCase();
  if (normalized.includes('critical') || normalized.includes('error')) return 'error';
  if (normalized.includes('warn')) return 'warning';
  return 'neutral';
}

function EventSummary({cardId, title, value, emptyText}) {
  return (
    <Card id={cardId} className={`${styles.card} ${styles.summaryCard}`} padding={3}>
      <span className={styles.cardLabel}>{title}</span>
      {value ? (
        <>
          <h3 className={styles.eventMessage}>{value.message}</h3>
          <p className={styles.eventMeta}>
            <span>{value.device_name || 'Unknown device'}</span>
            <Badge
              variant={severityVariant(value.severity || value.llm_status)}
              label={value.severity || value.llm_status || 'Unknown'}
            />
          </p>
          {value.routing_rule_name && (
            <p className={styles.eventDetail}>Rule: {value.routing_rule_name}</p>
          )}
          {(value.cause || value.pattern) && (
            <p className={styles.eventDetail}>{value.cause || value.pattern}</p>
          )}
          {value.timestamp && (
            <Timestamp className={styles.eventTime} value={value.timestamp} format="time" />
          )}
        </>
      ) : (
        <EmptyState title={emptyText} isCompact />
      )}
    </Card>
  );
}

function ModelOverview({cardId, title, value, kind}) {
  const work = value?.current || value?.recent;
  const event = work?.event || work;
  const isBusy = value?.worker === 'busy';
  const isUnloaded = kind === 'system-one' && value?.unloaded;
  const state = isUnloaded ? 'unloaded' : (isBusy ? 'busy' : 'idle');
  const stateLabel = isUnloaded ? 'Unloaded' : (isBusy ? 'Processing live' : 'Idle');
  const score = work?.score == null ? null : Math.round(work.score * 100);
  const confidence = work?.confidence == null
    ? null
    : Math.round(work.confidence * 100);

  return (
    <Card id={cardId} className={`${styles.card} ${styles.modelCard}`} padding={3}>
      <header className={styles.modelHeader}>
        <span className={styles.cardLabel}>{title}</span>
        <span className={styles.modelState} data-state={state}>
          <StatusDot
            variant={isUnloaded ? 'warning' : isBusy ? 'accent' : 'neutral'}
            label={stateLabel}
            isPulsing={isBusy}
          />
          {stateLabel}
        </span>
      </header>
      <h3 className={styles.modelName}>{value?.model || 'Model unavailable'}</h3>
      {kind === 'system-one' && (
        <p className={styles.querySlots}>
          <strong>{value?.activeCount ?? 0}/{value?.capacity ?? 1}</strong>
          <span>query slots active</span>
        </p>
      )}
      {isUnloaded && (
        <Banner
          status="warning"
          title="Model unloaded"
          description="Unloaded while the decision queue drains."
        />
      )}
      {value?.profile?.label && (
        <Badge variant="info" label={value.profile.label} />
      )}
      {work ? (
        <Card className={styles.currentWork} variant="muted" padding={2}>
          <Badge
            variant={value.current ? 'info' : 'neutral'}
            label={value.current ? 'Now processing' : 'Most recent'}
          />
          <strong>{event?.message || 'Event details unavailable'}</strong>
          <p className={styles.eventMeta}>
            <span>{event?.device_name || 'Unknown device'}</span>
            <Badge
              variant={severityVariant(event?.severity)}
              label={event?.severity || 'Unknown severity'}
            />
          </p>
          <div className={styles.workFooter}>
            <Badge
              variant="neutral"
              label={work.phase || work.status || (kind === 'system-one' ? 'Scored' : 'Finished')}
            />
            {(work.started_at || work.finished_at || work.submitted_at) && (
              <Timestamp
                value={work.started_at || work.finished_at || work.submitted_at}
                format="time"
              />
            )}
          </div>
          {score != null && (
            <ProgressBar value={score} label="Score" hasValueLabel variant="accent" />
          )}
          {confidence != null && (
            <ProgressBar
              value={confidence}
              label="Confidence"
              hasValueLabel
              variant="success"
            />
          )}
        </Card>
      ) : (
        <EmptyState title="Ready for the next event" isCompact />
      )}
    </Card>
  );
}

function DeterministicallySkipping({cardId, value}) {
  return (
    <EventSummary
      cardId={cardId}
      title="Latest rules-only route"
      value={value}
      emptyText="No recent rules-only event."
    />
  );
}

function System1Model({cardId, value}) {
  return <ModelOverview cardId={cardId} title="System 1 model" value={value} kind="system-one" />;
}

function SystemOneScreened({cardId, value}) {
  return (
    <EventSummary
      cardId={cardId}
      title="Latest System 1 screened out"
      value={value}
      emptyText="No event screened out by System 1 yet."
    />
  );
}

function Analysis({cardId, value}) {
  return (
    <EventSummary
      cardId={cardId}
      title="Latest completed analysis"
      value={value}
      emptyText="No completed reasoning analysis yet."
    />
  );
}

function ReasoningModel({cardId, value}) {
  return <ModelOverview cardId={cardId} title="Reasoning model" value={value} kind="reasoning" />;
}

function ActionableAnalysis({cardId, value}) {
  return (
    <EventSummary
      cardId={cardId}
      title="Latest actionable finding"
      value={value}
      emptyText="No actionable findings yet."
    />
  );
}

const columns = [
  {
    label: 'Pending Scoring',
    width: '1fr',
    cards: [
      {
        id: 'pending-scoring-card',
        component: PendingScoring,
        metric: 'pendingScoring',
        connectsTo: ['queue-1-card', 'deterministically-skipping-card'],
      },
      { id: 'deterministically-skipping-card', component: DeterministicallySkipping, metric: 'latestRulesOnly' },
    ],
  },
  {
    label: 'Queue 1',
    width: '0.65fr',
    cards: [{ id: 'queue-1-card', component: Queue, metric: 'systemOneQueued', connectsTo: ['system-1-model-card'] }],
  },
  {
    label: 'System 1 Model',
    width: '1.25fr',
    cards: [
      {
        id: 'system-1-model-card',
        component: System1Model,
        metric: 'systemOne',
        connectsTo: ['queue-2-card', 'system-one-screened-card'],
      },
      {
        id: 'system-one-screened-card',
        component: SystemOneScreened,
        metric: 'latestSystemOneScreened',
      },
    ],
  },
  {
    label: 'Queue 2',
    width: '0.65fr',
    cards: [{ id: 'queue-2-card', component: Queue, metric: 'reasoningQueued', connectsTo: ['reasoning-model-card'] }],
  },
  {
    label: 'Reasoning Model',
    width: '1.5fr',
    cards: [
      { id: 'reasoning-model-card', component: ReasoningModel, metric: 'reasoning', connectsTo: ['analysis-card','actionable-analysis-card'] },
      { id: 'analysis-card', component: Analysis, metric: 'latestAnalysis' },
    ],
  },
  {
    label: 'Actionable Analysis',
    width: '1.25fr',
    cards: [{ id: 'actionable-analysis-card', component: ActionableAnalysis, metric: 'latestActionable' }],
  },
];

export default function FlowTab() {
  const metrics = useFlowMetrics();

  return (

    <section
      className={styles.root}
      aria-label="Analysis summary"
    >
      <div
        className={styles.columns}
        style={{
          '--column-widths': columns
            .map(({ width }) => `minmax(0, ${width})`)
            .join(' '),
        }}
      >
        <ColumnCardLines
          styles={styles}
          columns={columns}
          activity={metrics.flowActivity}
        />
        {columns.map(({ label, cards }) => (
          <ColumnCards
            key={label}
            styles={styles}
            label={label}
            cards={cards}
            metrics={metrics}
          />
        ))}
      </div>
    </section>

  );
}
