import {useState} from 'react';
import FlowTab from './components/ingestion_flow/tabs/flow_tab/flowTab.jsx';
import AnalysisTab from './components/analysis/AnalysisTab.jsx';
import SettingsTab from './components/ingestion_flow/tabs/settings/settingsTab.jsx';
import SourcesTab from './components/sources/SourcesTab.jsx';
import styles from './App.module.css';
import {Tab, TabList} from '@astryxdesign/core/TabList';

export default function App() {
  const [value, setValue] = useState('sources');

  return (
    <main className={styles.appShell}>
      <TabList value={value} onChange={setValue} size="sm" layout="fill" hasDivider role="tablist">
        <Tab value="sources" label="Sources" panelId="sources-panel" />
        <Tab value="flow" label="Flow" panelId="flow-panel" />
        <Tab value="analysis" label="Analysis" panelId="analysis-panel" />
        <Tab value="configuration" label="Configuration" panelId="configuration-panel" />
      </TabList>

      {value === 'sources' && <section id="sources-panel" role="tabpanel"><SourcesTab /></section>}
      {value === 'flow' && <section id="flow-panel" role="tabpanel"><FlowTab /></section>}
      {value === 'analysis' && <section id="analysis-panel" role="tabpanel"><AnalysisTab /></section>}
      {value === 'configuration' && <section id="configuration-panel" role="tabpanel"><SettingsTab /></section>}
    </main>
  );
}
