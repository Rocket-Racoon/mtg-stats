import { useDraggable } from '@dnd-kit/core';
import type { ReactNode } from 'react';
import type { DragData } from './drag';

/** Something on a seat panel that can be dragged to another seat, by pointer or keyboard. */
export function Draggable({
  id,
  data,
  label,
  className,
  children,
}: {
  id: string;
  data: DragData;
  label: string;
  className: string;
  children: ReactNode;
}) {
  const { attributes, listeners, setNodeRef } = useDraggable({ id, data });
  return (
    <button
      type="button"
      ref={setNodeRef}
      className={`draggable ${className}`}
      {...attributes}
      {...listeners}
      aria-label={label}
    >
      {children}
    </button>
  );
}
