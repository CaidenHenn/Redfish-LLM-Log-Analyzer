import { useState } from "react";
import { Tab, TabList } from "@astryxdesign/core/TabList";
import ActionItemsTab from "./tabs/ActionItemsTab.jsx";
import AnalyzedLogsTab from "./tabs/AnalyzedLogsTab.jsx";
import RulesOnlyTab from "./tabs/RulesOnlyTab.jsx";
import SystemOneScreenedTab from "./tabs/SystemOneScreenedTab.jsx";
import styles from "./AnalysisTab.module.css";

const categories = [
  {
    value: "action-items",
    label: "Action Items",
    component: ActionItemsTab,
  },
  {
    value: "analyzed-logs",
    label: "Analyzed Logs",
    component: AnalyzedLogsTab,
  },
  {
    value: "rules-only",
    label: "Rules-only Logs",
    component: RulesOnlyTab,
  },
  {
    value: "system-one-screened",
    label: "System 1 Screened Out",
    component: SystemOneScreenedTab,
  },

];

export default function AnalysisTab() {
  const [category, setCategory] = useState("action-items");
  const selectedCategory =
    categories.find((item) => item.value === category) || categories[0];
  const SelectedTab = selectedCategory.component;

  return (
    <div className={styles.panel}>
      <header className={styles.header}>
        <p className={styles.eyebrow}>Log intelligence</p>
        <h1>Analysis</h1>
        <p>Review analyzed events by category.</p>
      </header>

      <TabList
        value={category}
        onChange={setCategory}
        size="sm"
        hasDivider
        role="tablist"
        aria-label="Analysis categories"
      >
        {categories.map((item) => (
          <Tab
            key={item.value}
            value={item.value}
            label={item.label}
            panelId={`analysis-${item.value}-panel`}
          />
        ))}
      </TabList>

      <section id={`analysis-${category}-panel`} role="tabpanel">
        <SelectedTab />
      </section>
    </div>
  );
}
