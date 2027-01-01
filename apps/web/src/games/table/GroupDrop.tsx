import { useDndContext, useDroppable } from '@dnd-kit/core';
import { accepts, type DragData, type GroupDropData } from './drag';

/** Where a life total is dropped to drain every opponent at once (S-6.4.7). */
export function GroupDrop({ sources }: GroupDropData) {
  const data: GroupDropData = { sources };
  const { setNodeRef, isOver } = useDroppable({ id: 'each-opponent', data });
  const { active } = useDndContext();
  const valid = accepts(active?.data.current as DragData | undefined, data);
  return (
    <div
      ref={setNodeRef}
      className="group-drop"
      data-drop={valid ? (isOver ? 'over' : 'valid') : undefined}
    >
      Each opponent
    </div>
  );
}
