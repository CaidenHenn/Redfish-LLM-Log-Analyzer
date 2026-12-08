import styles from "./Workspace.module.css";

export function Workspace({ children }) {
  return <div className={styles.workspace}>{children}</div>;
}

export function WorkspaceList({
  ariaLabel,
  headerStart,
  headerEnd,
  children,
  footer,
}) {
  return (
    <section className={styles.listPanel} aria-label={ariaLabel}>
      {(headerStart || headerEnd) && (
        <div className={styles.listHeader}>
          <span>{headerStart}</span>
          <span>{headerEnd}</span>
        </div>
      )}
      <div className={styles.listContent}>{children}</div>
      {footer && <div className={styles.listFooter}>{footer}</div>}
    </section>
  );
}

export function WorkspaceDetail({ children }) {
  return <section className={styles.detailPanel}>{children}</section>;
}
