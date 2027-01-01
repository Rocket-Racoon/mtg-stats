import {
  DndContext,
  KeyboardSensor,
  PointerSensor,
  closestCenter,
  useSensor,
  useSensors,
  type DragEndEvent,
} from '@dnd-kit/core';
import {
  SortableContext,
  sortableKeyboardCoordinates,
  useSortable,
  verticalListSortingStrategy,
} from '@dnd-kit/sortable';
import { CSS } from '@dnd-kit/utilities';
import { useEffect, useRef, type ReactNode } from 'react';
import { EditedMark } from './ConditionFields';
import { moveRow, placements, type Row } from './ranking';

function Item({
  row,
  index,
  last,
  place,
  name,
  edited,
  onMove,
  onTie,
}: {
  row: Row;
  index: number;
  last: boolean;
  place: number;
  name: string;
  edited: boolean;
  onMove: (to: number, button: HTMLButtonElement) => void;
  onTie: (tied: boolean) => void;
}) {
  const { attributes, listeners, setNodeRef, setActivatorNodeRef, transform, transition } =
    useSortable({ id: row.seat });
  const button = (label: string, off: boolean, to: number): ReactNode => (
    <button
      type="button"
      aria-label={`${label}: ${name}`}
      aria-disabled={off}
      onClick={(e) => {
        if (!off) onMove(to, e.currentTarget);
      }}
    >
      {label}
    </button>
  );
  return (
    <li ref={setNodeRef} style={{ transform: CSS.Translate.toString(transform), transition }}>
      <button
        type="button"
        ref={setActivatorNodeRef}
        className="drag-handle"
        {...attributes}
        {...listeners}
        aria-label={`Drag ${name}`}
      >
        <span aria-hidden="true">⠿</span>
      </button>
      <span className="placement-name">
        {place}. {name}
      </span>
      <EditedMark show={edited} />
      {button('Move up', index === 0, index - 1)}
      {button('Move down', last, index + 1)}
      <button
        type="button"
        aria-label={`Tie with the player above: ${name}`}
        aria-pressed={row.tied}
        aria-disabled={index === 0}
        onClick={() => {
          if (index > 0) onTie(!row.tied);
        }}
      >
        Tie with the player above
      </button>
    </li>
  );
}

/** The placements, reordered by drag (pointer or keyboard) or with buttons (S-6.7.3). */
export function PlacementList({
  rows,
  names,
  edited,
  onChange,
}: {
  rows: Row[];
  names: (seat: number) => string;
  edited: (seat: number) => boolean;
  onChange: (rows: Row[]) => void;
}) {
  const sensors = useSensors(
    useSensor(PointerSensor),
    useSensor(KeyboardSensor, { coordinateGetter: sortableKeyboardCoordinates }),
  );
  const places = placements(rows);
  // Reordering moves DOM nodes, which can drop the focus of the button that was pressed.
  const refocus = useRef<HTMLButtonElement | null>(null);
  useEffect(() => {
    refocus.current?.focus();
    refocus.current = null;
  }, [rows]);

  const name = (id: string | number) => names(Number(id));
  const onDragEnd = ({ active, over }: DragEndEvent) => {
    if (!over || active.id === over.id) return;
    const from = rows.findIndex((r) => r.seat === active.id);
    const to = rows.findIndex((r) => r.seat === over.id);
    onChange(moveRow(rows, from, to));
  };
  return (
    <DndContext
      sensors={sensors}
      collisionDetection={closestCenter}
      onDragEnd={onDragEnd}
      accessibility={{
        screenReaderInstructions: {
          draggable:
            'Press space to pick up, the arrow keys to move, space to drop, or escape to cancel.',
        },
        announcements: {
          onDragStart: ({ active }) => `Picked up ${name(active.id)}.`,
          onDragOver: ({ active, over }) =>
            over ? `${name(active.id)} is over ${name(over.id)}'s place.` : undefined,
          onDragEnd: ({ active, over }) =>
            over
              ? `${name(active.id)} was dropped in ${name(over.id)}'s place.`
              : `${name(active.id)} was dropped.`,
          onDragCancel: ({ active }) => `Moving ${name(active.id)} was cancelled.`,
        },
      }}
    >
      <SortableContext items={rows.map((r) => r.seat)} strategy={verticalListSortingStrategy}>
        <ol className="placements" aria-label="Placements">
          {rows.map((row, i) => (
            <Item
              key={row.seat}
              row={row}
              index={i}
              last={i === rows.length - 1}
              place={places[i]!}
              name={names(row.seat)}
              edited={edited(row.seat)}
              onMove={(to, button) => {
                refocus.current = button;
                onChange(moveRow(rows, i, to));
              }}
              onTie={(tied) => onChange(rows.map((r, j) => (j === i ? { ...r, tied } : r)))}
            />
          ))}
        </ol>
      </SortableContext>
    </DndContext>
  );
}
