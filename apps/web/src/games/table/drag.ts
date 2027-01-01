import {
  KeyboardSensor,
  PointerSensor,
  pointerWithin,
  rectIntersection,
  useSensor,
  useSensors,
  type CollisionDetection,
  type KeyboardCoordinateGetter,
} from '@dnd-kit/core';

/** What is being dragged over the table. */
export type Token = 'monarch' | 'initiative';

export type DragData =
  | { type: 'commander'; seat: number; commander: number }
  | { type: 'life'; seat: number }
  | { type: 'token'; token: Token; holder: number | null };

/** A seat panel as a drop target. */
export interface SeatDropData {
  seat: number;
  eliminated: boolean;
  /** This device may make the seat the monarch or give it the initiative. */
  canTake: boolean;
}

export function accepts(drag: DragData | undefined, target: SeatDropData | undefined): boolean {
  if (!drag || !target || target.eliminated) return false;
  if (drag.type === 'token') return target.canTake && target.seat !== drag.holder;
  return target.seat !== drag.seat;
}

const dragData = (data: { current?: unknown } | undefined) => data?.current as DragData;

/** Only valid seats collide: under the pointer, or under the moved item for the keyboard. */
export const collisionDetection: CollisionDetection = (args) => {
  const droppableContainers = args.droppableContainers.filter((c) =>
    accepts(dragData(args.active.data), c.data.current as SeatDropData),
  );
  const valid = { ...args, droppableContainers };
  return args.pointerCoordinates ? pointerWithin(valid) : rectIntersection(valid);
};

/** Each arrow key jumps to the next or previous valid seat, in seat order. */
const seatCoordinates: KeyboardCoordinateGetter = (event, { currentCoordinates, context }) => {
  const forward = event.code === 'ArrowRight' || event.code === 'ArrowDown';
  if (!forward && event.code !== 'ArrowLeft' && event.code !== 'ArrowUp') return undefined;
  event.preventDefault();
  const targets = context.droppableContainers
    .getEnabled()
    .filter((c) => accepts(dragData(context.active?.data), c.data.current as SeatDropData));
  const at = targets.findIndex((c) => c.id === context.over?.id);
  const next = at < 0 && !forward ? targets.length - 1 : at + (forward ? 1 : -1);
  const target = targets[(next + targets.length) % targets.length];
  const rect = target && context.droppableRects.get(target.id);
  const from = context.collisionRect;
  if (!rect || !from) return undefined;
  return {
    x: currentCoordinates.x + rect.left + rect.width / 2 - (from.left + from.width / 2),
    y: currentCoordinates.y + rect.top + rect.height / 2 - (from.top + from.height / 2),
  };
};

export function useTableSensors() {
  return useSensors(
    // A small distance, so that a tap or a click is not a drag.
    useSensor(PointerSensor, { activationConstraint: { distance: 8 } }),
    useSensor(KeyboardSensor, { coordinateGetter: seatCoordinates }),
  );
}
