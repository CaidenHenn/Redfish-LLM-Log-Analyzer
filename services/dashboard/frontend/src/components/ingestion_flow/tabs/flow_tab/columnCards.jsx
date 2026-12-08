export default function ColumnCards({styles, label, cards, metrics}) {
    return (
        <section className={styles.column} aria-label={label}>
            <div className={styles.cardList}>
                {cards.map(({id, component: Card, metric}) => (
                    <Card cardId={id} key={id} value={metrics[metric]} />
                ))}
            </div>
            
        </section>
    );
}
