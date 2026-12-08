import { Button } from "@astryxdesign/core/Button";
import { TextInput } from "@astryxdesign/core/TextInput";
import styles from "./Toolbar.module.css";

export function Toolbar({
  pagination,
  query,
  submittedQuery,
  onQueryChange,
  onSearch,
  onClearSearch,
  sourceInput,
  sourceOptions,
  sourceId,
  onSourceInputChange,
  onSourceFilter,
  onClearSource,
  sort,
  onSortChange,
  status,
  resultLabel,
}) {
  return (
    <div className={styles.toolbar}>
      <div className={styles.total}>
        <strong>{pagination.total.toLocaleString()}</strong>
        <span>{resultLabel}</span>
      </div>

      <form className={styles.search} onSubmit={onSearch}>
        <TextInput
          type="search"
          label="Search actionable logs"
          isLabelHidden
          value={query}
          placeholder="Search logs, devices, or causes"
          width="100%"
          containerClassName={styles.searchField}
          onChange={onQueryChange}
        />
        <Button type="submit" label="Search" variant="secondary" />
        {submittedQuery && (
          <Button label="Clear search" variant="ghost" onClick={onClearSearch}>
            Clear
          </Button>
        )}
      </form>

      <form className={styles.sourceFilter} onSubmit={onSourceFilter}>
        <TextInput
          label="Filter by source"
          isLabelHidden
          list="action-source-options"
          value={sourceInput}
          placeholder="All sources"
          width="14rem"
          onChange={onSourceInputChange}
        />
        <datalist id="action-source-options">
          {sourceOptions.map((source) => (
            <option key={source.id} value={source.id}>
              {source.name}
              {source.name !== source.id ? ` · ${source.id}` : ""}
            </option>
          ))}
        </datalist>
        <Button type="submit" label="Apply source filter" variant="secondary">
          Apply
        </Button>
        {sourceId && (
          <Button label="Clear source filter" variant="ghost" onClick={onClearSource}>
            Clear
          </Button>
        )}
      </form>

      <label className={styles.sort}>
        <span>Sort</span>
        <select value={sort} onChange={(event) => onSortChange(event.target.value)}>
          <option value="newest">Newest first</option>
          <option value="source-asc">Source A–Z</option>
          <option value="source-desc">Source Z–A</option>
        </select>
      </label>
      {status && <p className={styles.error}>{status}</p>}
    </div>
  );
}
