/**
 * Where each seat sits on the table (S-6.4.1): a 6 x 6 grid on which every seat spans 2 x 2, so
 * seats can't overlap or leave the table. Index 0 is at the bottom and the rest follow clockwise.
 */
export interface SeatSlot {
  column: number;
  row: number;
}

export const SEAT_SPAN = 2;
export const GRID_SIZE = 6;

const at = (column: number, row: number): SeatSlot => ({ column, row });

const LAYOUTS: readonly (readonly SeatSlot[])[] = [
  [],
  [at(3, 5)],
  [at(3, 5), at(3, 1)],
  [at(3, 5), at(2, 1), at(4, 1)],
  [at(3, 5), at(1, 3), at(3, 1), at(5, 3)],
  [at(3, 5), at(1, 3), at(2, 1), at(4, 1), at(5, 3)],
  [at(3, 5), at(1, 4), at(1, 2), at(3, 1), at(5, 2), at(5, 4)],
  [at(4, 5), at(2, 5), at(1, 3), at(1, 1), at(3, 1), at(5, 1), at(5, 3)],
  [at(3, 5), at(1, 5), at(1, 3), at(1, 1), at(3, 1), at(5, 1), at(5, 3), at(5, 5)],
];

/** The slots for `count` seats (0 to 8), in seat order. */
export function seatSlots(count: number): readonly SeatSlot[] {
  return LAYOUTS[count] ?? [];
}
