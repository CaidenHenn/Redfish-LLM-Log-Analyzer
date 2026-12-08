'use client';

import {useEffect, useState} from 'react';
import styles from './settingsTab.module.css';

const defaults = {
  enabled: false,
  high_threshold: 10,
  low_threshold: 5,
  active: false,
  system_entries: 0,
  decision_backlog: 0,
};

const policyDefaults = {
  context_size: 20,
  context_seconds: 900,
  repeat_threshold: 3,
  group_threshold: 4,
  critical_severity_enabled: true,
  repeated_pattern_enabled: true,
  group_burst_enabled: true,
  application_volume_requires_elevated_severity: true,
};

const ruleFields = [
  ['severity', 'Severity'], ['message', 'Message'], ['message_id', 'Message ID'],
  ['sensor_type', 'Sensor type'], ['entry_type', 'Event type'], ['category', 'Category'],
  ['device_id', 'Source ID'], ['device_name', 'Source name'],
];

function newRule(sourceType = 'application') {
  return {
    id: `rule-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
    name: 'New routing rule', enabled: true, source_type: sourceType,
    field: 'severity', operator: 'equals', value: 'error', route: 'review',
  };
}

export default function SettingsTab() {
  const [settings, setSettings] = useState(defaults);
  const [message, setMessage] = useState('Loading optimization settings…');
  const [saving, setSaving] = useState(false);
  const [rules, setRules] = useState([]);
  const [rulesMessage, setRulesMessage] = useState('Loading routing rules…');
  const [rulesSaving, setRulesSaving] = useState(false);
  const [policy, setPolicy] = useState(policyDefaults);
  const [policyMessage, setPolicyMessage] = useState('Loading deterministic policy…');
  const [policySaving, setPolicySaving] = useState(false);
  const [activePolicyType, setActivePolicyType] = useState('shared');

  async function load({quiet = false} = {}) {
    try {
      const response = await fetch('/api/optimization', {cache: 'no-store'});
      const body = await response.json();
      if (!response.ok || body.error) throw new Error(body.error || 'Unable to load settings');
      setSettings((current) => quiet ? {
        ...current,
        active: body.active,
        system_entries: body.system_entries,
        decision_backlog: body.decision_backlog,
        last_unloaded_at: body.last_unloaded_at,
        error: body.error,
      } : {...current, ...body});
      if (!quiet) setMessage('');
    } catch (error) {
      if (!quiet) setMessage(error.message);
    }
  }

  useEffect(() => {
    load();
    const timer = window.setInterval(() => load({quiet: true}), 2000);
    return () => window.clearInterval(timer);
  }, []);

  useEffect(() => {
    fetch('/api/routing-rules', {cache: 'no-store'}).then(async (response) => {
      const body = await response.json();
      if (!response.ok || body.error) throw new Error(body.error || 'Unable to load routing rules');
      setRules(body.rules || []);
      setRulesMessage('');
    }).catch((error) => setRulesMessage(error.message));
  }, []);

  useEffect(() => {
    fetch('/api/deterministic-policy', {cache: 'no-store'}).then(async (response) => {
      const body = await response.json();
      if (!response.ok || body.error) throw new Error(body.error || 'Unable to load deterministic policy');
      setPolicy({...policyDefaults, ...(body.policy || {})});
      setPolicyMessage('');
    }).catch((error) => setPolicyMessage(error.message));
  }, []);

  async function save(next) {
    setSaving(true);
    setMessage('Saving…');
    try {
      const response = await fetch('/api/optimization', {
        method: 'PUT',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({
          enabled: next.enabled,
          high_threshold: Number(next.high_threshold),
          low_threshold: Number(next.low_threshold),
        }),
      });
      const body = await response.json();
      if (!response.ok || body.error) throw new Error(body.error || 'Unable to save settings');
      setSettings((current) => ({...current, ...body}));
      setMessage('Saved');
    } catch (error) {
      setMessage(error.message);
      await load({quiet: true});
    } finally {
      setSaving(false);
    }
  }

  function toggle(enabled) {
    const next = {...settings, enabled};
    setSettings(next);
    save(next);
  }

  function submit(event) {
    event.preventDefault();
    save(settings);
  }

  function updateRule(index, patch) {
    setRules(rules.map((rule, position) => position === index ? {...rule, ...patch} : rule));
    setRulesMessage('Unsaved rule changes');
  }

  function moveRule(index, offset) {
    const matching = rules
      .map((rule, position) => ({rule, position}))
      .filter(({rule}) => rule.source_type === rules[index].source_type);
    const current = matching.findIndex(({position}) => position === index);
    const target = current + offset;
    if (target < 0 || target >= matching.length) return;
    const next = [...rules];
    const targetIndex = matching[target].position;
    [next[index], next[targetIndex]] = [next[targetIndex], next[index]];
    setRules(next);
    setRulesMessage('Unsaved rule changes');
  }

  async function saveRules() {
    setRulesSaving(true);
    setRulesMessage('Saving routing rules…');
    try {
      const response = await fetch('/api/routing-rules', {
        method: 'PUT', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({rules}),
      });
      const body = await response.json();
      if (!response.ok || body.error) throw new Error(body.error || 'Unable to save routing rules');
      setRules(body.rules || []);
      setRulesMessage('Routing rules saved');
    } catch (error) {
      setRulesMessage(error.message);
    } finally {
      setRulesSaving(false);
    }
  }

  function updatePolicy(name, value) {
    setPolicy((current) => ({...current, [name]: value}));
    setPolicyMessage('Unsaved policy changes');
  }

  async function savePolicy(event) {
    event.preventDefault();
    setPolicySaving(true);
    setPolicyMessage('Saving deterministic policy…');
    const next = {
      ...policy,
      context_size: Number(policy.context_size),
      context_seconds: Number(policy.context_seconds),
      repeat_threshold: Number(policy.repeat_threshold),
      group_threshold: Number(policy.group_threshold),
    };
    try {
      const response = await fetch('/api/deterministic-policy', {
        method: 'PUT', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({policy: next}),
      });
      const body = await response.json();
      if (!response.ok || body.error) throw new Error(body.error || 'Unable to save deterministic policy');
      setPolicy({...policyDefaults, ...(body.policy || {})});
      setPolicyMessage('Deterministic policy saved');
    } catch (error) {
      setPolicyMessage(error.message);
    } finally {
      setPolicySaving(false);
    }
  }

  const activeSourceType = activePolicyType === 'shared' ? 'redfish' : activePolicyType;
  const visibleRules = rules
    .map((rule, index) => ({rule, index}))
    .filter(({rule}) => rule.source_type === activeSourceType);

  return (
    <section className={styles.page}>
      <div className={styles.panel}>
        <label className={styles.switchRow}>
          <span>Enable Same Device Model Optimization</span>
          <input type="checkbox" checked={settings.enabled} onChange={(event) => toggle(event.target.checked)} disabled={saving} />
        </label>

        <p className={styles.description}>
          Gives the decision model priority on a shared device by unloading System 1 when its
          input queue is larger and the decision backlog passes the high limit.
        </p>

        <form className={styles.form} onSubmit={submit}>
          <label>
            Pause above
            <input
              type="number"
              min="2"
              max="10000"
              value={settings.high_threshold}
              onChange={(event) => setSettings({...settings, high_threshold: event.target.value})}
            />
            decisions
          </label>
          <label>
            Resume at
            <input
              type="number"
              min="0"
              max="9999"
              value={settings.low_threshold}
              onChange={(event) => setSettings({...settings, low_threshold: event.target.value})}
            />
            decisions
          </label>
          <button type="submit" disabled={saving}>Save limits</button>
        </form>

        <div className={styles.status} data-active={settings.active}>
          <span className={styles.indicator} />
          <div>
            <strong>{settings.active ? 'System 1 unloaded' : 'System 1 loaded and available'}</strong>
            <p>
              {settings.system_entries} System 1 entries · {settings.decision_backlog} decisions waiting
            </p>
            {settings.error ? <p className={styles.error}>{settings.error}</p> : null}
          </div>
        </div>
        {message ? <p className={styles.message}>{message}</p> : null}

        <section className={styles.policySection}>
          <header className={styles.rulesHeader}>
            <div>
              <h2>Deterministic routing policy</h2>
              <p>Choose which built-in checks require System 1 review. Events that match none of the enabled checks are routed to Rules Only.</p>
            </div>
          </header>

          <form className={styles.policyForm} onSubmit={savePolicy}>
            <div className={styles.sourceTabs} role="tablist" aria-label="Deterministic policy source type">
              <button type="button" role="tab" aria-selected={activePolicyType === 'shared'} data-active={activePolicyType === 'shared'} onClick={() => setActivePolicyType('shared')}><span>Redfish + shared</span><small>{rules.filter((rule) => rule.source_type === 'redfish').length}</small></button>
              <button type="button" role="tab" aria-selected={activePolicyType === 'application'} data-active={activePolicyType === 'application'} onClick={() => setActivePolicyType('application')}><span>Application</span><small>{rules.filter((rule) => rule.source_type === 'application').length}</small></button>
            </div>
            <div className={styles.policyGroups}>
              <section className={styles.policyGroup} data-active={activePolicyType === 'shared'} role="tabpanel">
                <header><h3>All source types</h3><p>Shared defaults for Redfish and Application events.</p></header>
                <div className={styles.policyGrid}>
                  <label className={styles.policyRule}>
                    <input type="checkbox" checked={policy.critical_severity_enabled} onChange={(event) => updatePolicy('critical_severity_enabled', event.target.checked)} />
                    <span><strong>Critical severity</strong><small>Review events whose severity is Critical.</small></span>
                  </label>
                  <label className={styles.policyRule}>
                    <input type="checkbox" checked={policy.repeated_pattern_enabled} onChange={(event) => updatePolicy('repeated_pattern_enabled', event.target.checked)} />
                    <span><strong>Repeated message pattern</strong><small>Review when a Message ID reaches the configured count.</small></span>
                    <input className={styles.policyNumber} type="number" min="2" max="1000" aria-label="Repeated pattern threshold" value={policy.repeat_threshold} disabled={!policy.repeated_pattern_enabled} onChange={(event) => updatePolicy('repeat_threshold', event.target.value)} />
                  </label>
                  <label className={styles.policyRule}>
                    <input type="checkbox" checked={policy.group_burst_enabled} onChange={(event) => updatePolicy('group_burst_enabled', event.target.checked)} />
                    <span><strong>Sensor or event group burst</strong><small>Review when a sensor or entry group reaches the configured count.</small></span>
                    <input className={styles.policyNumber} type="number" min="2" max="1000" aria-label="Group burst threshold" value={policy.group_threshold} disabled={!policy.group_burst_enabled} onChange={(event) => updatePolicy('group_threshold', event.target.value)} />
                  </label>
                </div>
              </section>

              <section className={styles.policyGroup} data-active={activePolicyType === 'application'} role="tabpanel">
                <header><h3>Application</h3><p>Application-specific volume behavior.</p></header>
                <div className={styles.policyGrid}>
                  <label className={styles.policyRule}>
                    <input type="checkbox" checked={policy.application_volume_requires_elevated_severity} onChange={(event) => updatePolicy('application_volume_requires_elevated_severity', event.target.checked)} />
                    <span><strong>Require elevated severity</strong><small>Only use repetition and bursts for application logs at Warning or higher.</small></span>
                  </label>
                </div>
              </section>

            </div>

            <div className={styles.contextControls}>
              <label><span>Recent events considered</span><input type="number" min="1" max="1000" value={policy.context_size} onChange={(event) => updatePolicy('context_size', event.target.value)} /></label>
              <label><span>Context window (seconds)</span><input type="number" min="1" max="86400" value={policy.context_seconds} onChange={(event) => updatePolicy('context_seconds', event.target.value)} /></label>
              <button type="submit" disabled={policySaving}>{policySaving ? 'Saving…' : 'Save deterministic policy'}</button>
            </div>
          </form>
          {policyMessage && <p className={styles.message}>{policyMessage}</p>}

          <section className={styles.customPolicies}>
          <header className={styles.rulesHeader}>
            <div>
              <h2>Additional {activeSourceType} policies</h2>
              <p>Add field-based policies beyond the defaults above. The first enabled policy that matches an event wins.</p>
            </div>
            <button type="button" onClick={() => {setRules([...rules, newRule(activeSourceType)]); setRulesMessage('Unsaved policy changes');}}>+ Add policy</button>
          </header>

          <div className={styles.ruleList} role="tabpanel">
            {visibleRules.map(({rule, index}, position) => <article className={styles.rule} key={rule.id}>
              <div className={styles.ruleOrder}>
                <strong>{position + 1}</strong>
                <button type="button" disabled={position === 0} onClick={() => moveRule(index, -1)} aria-label="Move rule up">↑</button>
                <button type="button" disabled={position === visibleRules.length - 1} onClick={() => moveRule(index, 1)} aria-label="Move rule down">↓</button>
              </div>
              <label className={styles.enabled}><input type="checkbox" checked={rule.enabled} onChange={(event) => updateRule(index, {enabled: event.target.checked})} />Enabled</label>
              <label><span>Name</span><input value={rule.name} onChange={(event) => updateRule(index, {name: event.target.value})} /></label>
              <label><span>Source type</span><select value={rule.source_type} onChange={(event) => updateRule(index, {source_type: event.target.value})}><option value="application">Application</option><option value="redfish">Redfish</option></select></label>
              <label><span>Field</span><select value={rule.field} onChange={(event) => updateRule(index, {field: event.target.value})}>{ruleFields.map(([value, label]) => <option value={value} key={value}>{label}</option>)}</select></label>
              <label><span>Operator</span><select value={rule.operator} onChange={(event) => updateRule(index, {operator: event.target.value})}><option value="equals">Equals</option><option value="not_equals">Does not equal</option><option value="contains">Contains</option><option value="not_contains">Does not contain</option><option value="regex">Regular expression</option></select></label>
              <label><span>Value</span><input value={rule.value} onChange={(event) => updateRule(index, {value: event.target.value})} /></label>
              <label><span>Route to</span><select value={rule.route} onChange={(event) => updateRule(index, {route: event.target.value})}><option value="rules_only">Rules Only</option><option value="review">Review with System 1</option></select></label>
              <button type="button" className={styles.removeRule} onClick={() => {setRules(rules.filter((_, position) => position !== index)); setRulesMessage('Unsaved rule changes');}}>Remove</button>
            </article>)}
            {!visibleRules.length && <p className={styles.noRules}>No additional {activeSourceType} policies. The defaults above control these events.</p>}
          </div>

          <footer className={styles.rulesFooter}>
            <p>Policies affect new events and events you explicitly re-analyze. A Rules Only policy can override critical-event review, so keep narrow exceptions before broad policies.</p>
            <button type="button" disabled={rulesSaving} onClick={saveRules}>{rulesSaving ? 'Saving…' : 'Save additional policies'}</button>
          </footer>
          {rulesMessage && <p className={styles.message}>{rulesMessage}</p>}
          </section>
        </section>
      </div>
    </section>
  );
}
