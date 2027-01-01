import { useId, useRef, useState, type KeyboardEvent } from 'react';

export interface SeatMenuItem {
  label: string;
  disabled?: boolean;
  /** `opener` is the menu button, which takes the focus back after a dialog. */
  onSelect: (opener: HTMLElement | null) => void;
}

/**
 * The actions of a seat (S-6.4.6), as a disclosure: a button that shows plain buttons, so Tab,
 * Enter and Space are all it needs. Escape closes it.
 */
export function SeatMenu({ items }: { items: readonly SeatMenuItem[] }) {
  const [open, setOpen] = useState(false);
  const itemsId = useId();
  const toggleRef = useRef<HTMLButtonElement>(null);

  const onKeyDown = (event: KeyboardEvent) => {
    if (!open || event.key !== 'Escape') return;
    event.preventDefault();
    setOpen(false);
    toggleRef.current?.focus();
  };

  return (
    <div className="seat-menu" onKeyDown={onKeyDown}>
      <button
        type="button"
        ref={toggleRef}
        aria-expanded={open}
        aria-controls={open ? itemsId : undefined}
        onClick={() => setOpen(!open)}
      >
        Seat menu
      </button>
      {open && (
        <div id={itemsId}>
          {items.map((item) => (
            <button
              key={item.label}
              type="button"
              aria-disabled={item.disabled}
              onClick={() => {
                if (item.disabled) return;
                setOpen(false);
                item.onSelect(toggleRef.current);
              }}
            >
              {item.label}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
