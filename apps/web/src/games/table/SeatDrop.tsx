import { useDndContext, useDroppable } from '@dnd-kit/core';
import type { CSSProperties, ReactNode } from 'react';
import { accepts, type DragData, type SeatDropData } from './drag';

/** A seat's cell on the table, highlighted while it is a valid target of the drag. */
export function SeatDrop({
  data,
  style,
  children,
}: {
  data: SeatDropData;
  style: CSSProperties;
  children: ReactNode;
}) {
  const { setNodeRef, isOver } = useDroppable({ id: `seat-${data.seat}`, data });
  const { active } = useDndContext();
  const valid = accepts(active?.data.current as DragData | undefined, data);
  return (
    <li ref={setNodeRef} style={style} data-drop={valid ? (isOver ? 'over' : 'valid') : undefined}>
      {children}
    </li>
  );
}
