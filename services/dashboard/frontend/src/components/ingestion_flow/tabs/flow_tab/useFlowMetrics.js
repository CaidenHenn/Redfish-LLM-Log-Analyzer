import { useEffect, useRef, useState } from 'react';

const initialMetrics = {
  pendingScoring: null,
  systemOneQueued: null,
  reasoningQueued: null,
  systemOne: null,
  reasoning: null,
  latestRulesOnly: null,
  latestSystemOneScreened: null,
  latestAnalysis: null,
  latestActionable: null,
  flowActivity: {sequence: 0, movements: []},
};

const stagePaths = {
  rules_only: ['pending-scoring-card-deterministically-skipping-card'],
  system_one: ['pending-scoring-card-queue-1-card'],
  system_one_active: ['queue-1-card-system-1-model-card'],
  system_one_screened_out: ['system-1-model-card-system-one-screened-card'],
  reasoning_queued: ['system-1-model-card-queue-2-card'],
  reasoning_active: ['queue-2-card-reasoning-model-card'],
  analysis_complete: ['reasoning-model-card-analysis-card'],
  actionable: ['reasoning-model-card-actionable-analysis-card'],
};

const flowCursorKey = 'redfish-flow-cursor-v1';

function loadFlowCursor() {
  try {
    const value = Number(window.localStorage.getItem(flowCursorKey));
    return Number.isSafeInteger(value) && value > 0 ? value : null;
  } catch (_error) {
    return null;
  }
}

function saveFlowCursor(cursor) {
  try {
    window.localStorage.setItem(flowCursorKey, String(cursor));
  } catch (_error) {
    // Animation remains live for this session when storage is unavailable.
  }
}

async function getJson(path) {
  const response = await fetch(path);
  const data = await response.json();
  if (!response.ok) {
    throw new Error(data.error || `Request failed (${response.status})`);
  }
  return data;
}

export default function useFlowMetrics() {
  const [metrics, setMetrics] = useState(initialMetrics);
  const systemOneQueueRef = useRef(0);
  const systemOneUnloadedRef = useRef(false);

  useEffect(() => {
    let active = true;
    let flowCursor = loadFlowCursor();
    let flowRequestInFlight = false;
    let analyzerRequestInFlight = false;
    let managerRequestInFlight = false;
    const directSystemOneEvents = new Set();
    const seenMovementIds = new Set();

    const refreshPipeline = () => {
      if (!analyzerRequestInFlight) {
        analyzerRequestInFlight = true;
        getJson('/api/analyzer-status')
          .then((analyzer) => {
            if (!active) return;
            setMetrics((current) => {
              const systemOneActive = current.systemOne?.activeCount ?? 0;
              const displayedSystemOneQueue = Math.max(
                0,
                (analyzer.system_one_waiting ?? 0) - systemOneActive,
              );
              systemOneQueueRef.current = displayedSystemOneQueue;
              return {
                ...current,
                pendingScoring: analyzer.pending_scoring ?? 0,
                systemOneQueued: displayedSystemOneQueue,
                latestSystemOneScreened: analyzer.latest_system_one_screened
                  ?? current.latestSystemOneScreened,
                systemOne: current.systemOne && {
                  ...current.systemOne,
                  capacity: analyzer.system_one_concurrency ?? 1,
                },
              };
            });
          })
          .catch(() => {})
          .finally(() => { analyzerRequestInFlight = false; });
      }

      if (!managerRequestInFlight) {
        managerRequestInFlight = true;
        getJson('/api/llm-status')
          .then((manager) => {
            if (!active) return;
            const systemOne = manager.system_one || {};
            const systemOneActive = systemOne.active?.length
              ?? (systemOne.current ? 1 : 0);
            systemOneUnloadedRef.current = manager.optimization?.active ?? false;

            setMetrics((current) => ({
              ...current,
              reasoningQueued: manager.counts?.queued ?? 0,
              systemOne: {
                worker: systemOne.worker,
                model: systemOne.model,
                profile: systemOne.profile,
                activeCount: systemOneActive,
                capacity: current.systemOne?.capacity ?? 1,
                unloaded: manager.optimization?.active ?? false,
                current: systemOne.active?.[0] ?? systemOne.current ?? null,
                recent: systemOne.recent?.[0] ?? null,
              },
              reasoning: {
                worker: manager.worker,
                model: manager.model,
                profile: manager.prompt_profile,
                current: manager.current ?? null,
                recent: manager.recent?.[0] ?? null,
              },
            }));
          })
          .catch(() => {})
          .finally(() => { managerRequestInFlight = false; });
      }
    };

    const refreshAnalyses = async () => {
      try {
        const [data, queried] = await Promise.all([
          getJson('/api/analyses?page=1&page_size=25'),
          getJson('/api/analyses?route=queried&page=1&page_size=10'),
        ]);
        if (!active) return;

        const latestRulesOnly = data.items?.find((item) => !item.llm_queried) ?? null;
        const latestAnalysis = queried.items?.find(
          (item) => item.llm_status !== 'screened_out',
        ) ?? null;

        setMetrics((current) => ({
          ...current,
          latestRulesOnly,
          latestAnalysis,
          latestActionable: data.actionables?.[0] ?? null,
        }));
      } catch (_error) {
        // Retain the last successful values while Graylog is unavailable.
      }
    };

    const refreshFlow = async () => {
      if (document.hidden || flowRequestInFlight) return;
      flowRequestInFlight = true;
      try {
        const data = await getJson(`/api/flow-events?after=${flowCursor ?? 0}&limit=500`);
        if (!active || document.hidden) return;

        if (
          flowCursor == null
          || flowCursor < Math.max(0, data.oldest_cursor - 1)
          || flowCursor > data.latest_cursor
        ) {
          flowCursor = data.latest_cursor;
          saveFlowCursor(flowCursor);
          return;
        }

        const eventPathCounts = new Map();
        const movements = (data.items || []).flatMap((event, eventIndex) => {
          let paths = stagePaths[event.stage] || [];
          if (
            event.stage === 'system_one'
            && systemOneQueueRef.current === 0
            && !systemOneUnloadedRef.current
          ) {
            paths = [
              'pending-scoring-card-queue-1-card',
              'queue-1-card-system-1-model-card',
            ];
            directSystemOneEvents.add(event.event_id);
            if (directSystemOneEvents.size > 2000) {
              directSystemOneEvents.delete(directSystemOneEvents.values().next().value);
            }
          } else if (
            event.stage === 'system_one_active'
            && directSystemOneEvents.has(event.event_id)
          ) {
            paths = [];
            directSystemOneEvents.delete(event.event_id);
          }
          const previousPaths = eventPathCounts.get(event.event_id) || 0;
          eventPathCounts.set(event.event_id, previousPaths + paths.length);
          return paths.flatMap((connectionId, pathIndex) => {
            const movementId = `${event.id}-${connectionId}`;
            if (seenMovementIds.has(movementId)) return [];
            seenMovementIds.add(movementId);
            if (seenMovementIds.size > 10000) {
              seenMovementIds.delete(seenMovementIds.values().next().value);
            }
            return [{
              id: movementId,
              eventId: event.event_id,
              connectionId,
              delayMs: eventIndex * 24 + (previousPaths + pathIndex) * 300,
            }];
          });
        });
        flowCursor = data.cursor;
        saveFlowCursor(flowCursor);

        if (movements.length) {
          setMetrics((current) => ({
            ...current,
            flowActivity: {
              sequence: current.flowActivity.sequence + 1,
              movements,
            },
          }));
        }
      } catch (_error) {
        // Keep the cursor so an interrupted request is replayed on recovery.
      } finally {
        flowRequestInFlight = false;
      }
    };

    refreshPipeline();
    refreshAnalyses();
    refreshFlow();
    const handleVisibilityChange = () => {
      document.documentElement.toggleAttribute('data-flow-paused', document.hidden);
      if (!document.hidden) refreshFlow();
    };
    document.addEventListener('visibilitychange', handleVisibilityChange);
    const pipelineTimer = window.setInterval(refreshPipeline, 2000);
    const analysesTimer = window.setInterval(refreshAnalyses, 10000);
    const flowTimer = window.setInterval(refreshFlow, 1000);

    return () => {
      active = false;
      window.clearInterval(pipelineTimer);
      window.clearInterval(analysesTimer);
      window.clearInterval(flowTimer);
      document.removeEventListener('visibilitychange', handleVisibilityChange);
      document.documentElement.removeAttribute('data-flow-paused');
    };
  }, []);

  return metrics;
}
