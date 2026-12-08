import { Fragment, useEffect, useLayoutEffect, useRef, useState } from "react";

const HORIZONTAL_Y_OFFSET = -40;

function getConnectionPairs(columns) {
  return columns.flatMap(({ cards }) =>
    cards.flatMap(({ id, connectsTo = [] }) =>
      connectsTo.map((destinationId) => [id, destinationId]),
    ),
  );
}

function getLine(start, end, container) {
  const startRect = start.getBoundingClientRect();
  const endRect = end.getBoundingClientRect();
  const containerRect = container.getBoundingClientRect();
  const startCenterX = startRect.left + startRect.width / 2;
  const endCenterX = endRect.left + endRect.width / 2;
  const sameColumn =
    Math.abs(startCenterX - endCenterX) <
    Math.min(startRect.width, endRect.width) / 2;

  if (sameColumn) {
    const overlapLeft = Math.max(startRect.left, endRect.left);
    const overlapRight = Math.min(startRect.right, endRect.right);
    const connectionX =
      overlapLeft <= overlapRight
        ? (overlapLeft + overlapRight) / 2
        : (startCenterX + endCenterX) / 2;

    return {
      x1: connectionX - containerRect.left,
      y1: startRect.bottom - containerRect.top,
      x2: connectionX - containerRect.left,
      y2: endRect.top - containerRect.top,
      isSameColumn: true,
    };
  }

  const overlapTop = Math.max(startRect.top, endRect.top);
  const overlapBottom = Math.min(startRect.bottom, endRect.bottom);
  const averageCenterY =
    (startRect.top + startRect.height / 2 + endRect.top + endRect.height / 2) /
    2;
  const connectionY =
    overlapTop <= overlapBottom
      ? Math.min(Math.max(averageCenterY, overlapTop), overlapBottom)
      : averageCenterY;

  return {
    x1: startRect.right - containerRect.left,
    y1: connectionY - containerRect.top,
    x2: endRect.left - containerRect.left,
    y2: connectionY - containerRect.top,
    isSameColumn: false,
    overlapTop: overlapTop - containerRect.top,
    overlapBottom: overlapBottom - containerRect.top,
  };
}

function getPath({ x1, y1, x2, y2, isSameColumn }) {
  if (isSameColumn) return `M ${x1} ${y1} V ${y2}`;
  return `M ${x1} ${y1} H ${x2}`;
}

function MovingDot({ styles, movement, path, x1, y1, onFinished }) {
  const dotRef = useRef(null);
  const pathRef = useRef(null);
  const onFinishedRef = useRef(onFinished);
  onFinishedRef.current = onFinished;

  useEffect(() => {
    const dot = dotRef.current;
    const movementPath = pathRef.current;
    if (!dot || !movementPath) return undefined;

    const duration = 300;
    const pathLength = movementPath.getTotalLength();
    let frameId = null;
    let pausedAt = null;
    let startAt = performance.now() + movement.delayMs;

    dot.style.opacity = "0";
    dot.setAttribute("cx", String(x1));
    dot.setAttribute("cy", String(y1));

    const draw = (now) => {
      if (now < startAt) {
        frameId = window.requestAnimationFrame(draw);
        return;
      }

      const progress = Math.min((now - startAt) / duration, 1);
      const point = movementPath.getPointAtLength(pathLength * progress);
      dot.style.opacity = "1";
      dot.setAttribute("cx", String(point.x));
      dot.setAttribute("cy", String(point.y));
      if (progress < 1) {
        frameId = window.requestAnimationFrame(draw);
      } else {
        onFinishedRef.current(movement.id);
      }
    };

    const handleVisibilityChange = () => {
      if (document.hidden) {
        pausedAt = performance.now();
        if (frameId != null) window.cancelAnimationFrame(frameId);
        frameId = null;
      } else {
        if (pausedAt != null) {
          startAt += performance.now() - pausedAt;
          pausedAt = null;
        }
        if (frameId == null) frameId = window.requestAnimationFrame(draw);
      }
    };
    document.addEventListener("visibilitychange", handleVisibilityChange);
    if (document.hidden) pausedAt = performance.now();
    else frameId = window.requestAnimationFrame(draw);

    return () => {
      document.removeEventListener("visibilitychange", handleVisibilityChange);
      if (frameId != null) window.cancelAnimationFrame(frameId);
    };
  }, [movement.id, movement.delayMs, path, x1, y1]);

  return (
    <>
      <path ref={pathRef} d={path} fill="none" stroke="none" />
      <circle ref={dotRef} className={styles.movingDot} cx={x1} cy={y1} r="5" />
    </>
  );
}

export default function ColumnCardLines({ styles, columns, activity }) {
  const svgRef = useRef(null);
  const lockedHorizontalYRef = useRef(null);
  const [drawing, setDrawing] = useState({ width: 1, height: 1, lines: [] });
  const [activeMovements, setActiveMovements] = useState([]);

  useEffect(() => {
    if (!activity?.movements?.length) return;
    setActiveMovements((current) => {
      const existing = new Set(current.map(({ id }) => id));
      return [
        ...current,
        ...activity.movements.filter(({ id }) => !existing.has(id)),
      ];
    });
  }, [activity]);

  useLayoutEffect(() => {
    const container = svgRef.current?.parentElement;
    if (!container) return undefined;

    let lockTimer = null;

    const draw = (lockHorizontal = false) => {
      const containerRect = container.getBoundingClientRect();
      const lines = getConnectionPairs(columns).flatMap(([startId, endId]) => {
        const start = document.getElementById(startId);
        const end = document.getElementById(endId);
        if (!start || !end) return [];

        const id = `${startId}-${endId}`;
        const line = getLine(start, end, container);
        return [{ id, ...line }];
      });

      const horizontalLines = lines.filter(({ isSameColumn }) => !isSameColumn);
      if (horizontalLines.length) {
        let sharedY = lockedHorizontalYRef.current;

        if (sharedY == null) {
          const averageY =
            horizontalLines.reduce((sum, line) => sum + line.y1, 0) /
            horizontalLines.length;
          const sharedTop = Math.max(
            ...horizontalLines.map(({ overlapTop }) => overlapTop),
          );
          const sharedBottom = Math.min(
            ...horizontalLines.map(({ overlapBottom }) => overlapBottom),
          );
          const centeredY =
            sharedTop <= sharedBottom
              ? Math.min(Math.max(averageY, sharedTop), sharedBottom)
              : averageY;
          sharedY = centeredY + HORIZONTAL_Y_OFFSET;

          if (lockHorizontal) lockedHorizontalYRef.current = sharedY;
        }

        horizontalLines.forEach((line) => {
          line.y1 = sharedY;
          line.y2 = sharedY;
        });
      }

      setDrawing({
        width: Math.max(containerRect.width, 1),
        height: Math.max(containerRect.height, 1),
        lines,
      });
    };

    const drawAndScheduleLock = () => {
      lockedHorizontalYRef.current = null;
      draw();
      if (lockTimer != null) window.clearTimeout(lockTimer);
      lockTimer = window.setTimeout(() => draw(true), 100);
    };

    const observer = new ResizeObserver(drawAndScheduleLock);
    observer.observe(container);
    columns
      .flatMap(({ cards }) => cards)
      .forEach(({ id }) => {
        const card = document.getElementById(id);
        if (card) observer.observe(card);
      });
    window.addEventListener("resize", drawAndScheduleLock);
    drawAndScheduleLock();

    return () => {
      observer.disconnect();
      if (lockTimer != null) window.clearTimeout(lockTimer);
      window.removeEventListener("resize", drawAndScheduleLock);
    };
  }, [columns]);

  return (
    <svg
      ref={svgRef}
      className={styles.connections}
      viewBox={`0 0 ${drawing.width} ${drawing.height}`}
      preserveAspectRatio="none"
      aria-hidden="true"
    >
      {drawing.lines.map((line) => {
        const { id, x1, y1 } = line;
        const path = getPath(line);
        const movements = activeMovements.filter(
          ({ connectionId }) => connectionId === id,
        );

        return (
          <Fragment key={id}>
            <path className={styles.connectionPath} d={path} />
            {movements.map((movement) => (
              <MovingDot
                styles={styles}
                movement={movement}
                key={movement.id}
                path={path}
                x1={x1}
                y1={y1}
                onFinished={(movementId) => {
                  setActiveMovements((current) =>
                    current.filter(({ id }) => id !== movementId),
                  );
                }}
              />
            ))}
          </Fragment>
        );
      })}
    </svg>
  );
}
