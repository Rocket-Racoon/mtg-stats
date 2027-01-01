import type { GameState, Seat } from '@mtg-stats/game-core';
import { useState } from 'react';
import {
  Modal,
  Pressable,
  ScrollView,
  StyleSheet,
  Text,
  View,
  useWindowDimensions,
} from 'react-native';
import { AppButton } from '../components/AppButton';
import { LifeControl } from './LifeControl';
import {
  REASON_LABEL,
  commanderName,
  damageReceived,
  seatLabel,
  seatName,
  seatsInOrder,
} from './seatInfo';

/** Columns of the opponents' grid, so that up to seven tiles fit without scrolling. */
function columnsFor(count: number, landscape: boolean): number {
  if (landscape) return count > 4 ? 3 : count > 1 ? 2 : 1;
  return count > 3 ? 2 : 1;
}

function counters(state: GameState, seat: Seat): string[] {
  const lines = [
    `Life: ${seat.life}`,
    `Poison: ${seat.poison}`,
    `Energy: ${seat.energy}`,
    `Experience: ${seat.experience}`,
    ...seat.commanders.map(
      (_, i) => `${commanderName(seat, i)} tax: ${(seat.commander_cast[i] ?? 0) * 2}`,
    ),
  ];
  if (state.monarch === seat.seat) lines.push('Monarch');
  if (state.initiative === seat.seat) lines.push('Initiative');
  if (seat.elimination_reason) {
    lines.push(`Eliminated: ${REASON_LABEL[seat.elimination_reason]}`);
  }
  return lines;
}

function DetailSheet({
  state,
  seat,
  onClose,
}: {
  state: GameState;
  seat: Seat;
  onClose: () => void;
}) {
  const damage = damageReceived(state, seat.seat);
  return (
    <Modal transparent animationType="none" onRequestClose={onClose}>
      <View style={styles.backdrop}>
        <View style={styles.sheet} testID="seat-sheet" accessibilityViewIsModal>
          <ScrollView>
            <Text accessibilityRole="header" style={styles.name}>
              {seatName(seat)}
            </Text>
            {counters(state, seat).map((line) => (
              <Text key={line}>{line}</Text>
            ))}
            <Text accessibilityRole="header" style={styles.name}>
              Commander damage received
            </Text>
            {damage.length === 0 ? <Text>None</Text> : null}
            {damage.map((entry) => (
              <Text key={entry.key}>
                {entry.from}: {entry.amount}
              </Text>
            ))}
          </ScrollView>
          <AppButton label="Close" onPress={onClose} />
        </View>
      </View>
    </Modal>
  );
}

/**
 * The table on a player's own phone (S-6.5.1): their seat large, everyone else compact. The tree
 * is the same in both orientations, so rotating keeps the state of the seats.
 */
export function PersonalTable({
  state,
  mySeat,
  canChange = false,
  onLifeChange,
}: {
  state: GameState;
  /** Null for someone without a seat, who sees everyone compact. */
  mySeat: number | null;
  /** Whether my life can be changed from this phone. */
  canChange?: boolean;
  onLifeChange?: (seat: number, delta: number) => void;
}) {
  const { width, height } = useWindowDimensions();
  const landscape = width > height;
  const [openSeat, setOpenSeat] = useState<number | null>(null);

  const seats = seatsInOrder(state);
  const me = seats.find((seat) => seat.seat === mySeat);
  // Start with the player after me, as around the table.
  const at = me ? seats.indexOf(me) : -1;
  const opponents = at < 0 ? seats : [...seats.slice(at + 1), ...seats.slice(0, at)];
  const columns = columnsFor(opponents.length, landscape);
  const rows = Math.ceil(opponents.length / columns);
  const opened = seats.find((seat) => seat.seat === openSeat);

  return (
    <View
      style={[styles.table, { flexDirection: landscape ? 'row' : 'column' }]}
      testID="personal-table"
    >
      <View style={styles.opponents} testID="opponents">
        {opponents.map((seat) => {
          const fromMe = damageReceived(state, seat.seat).filter(
            (entry) => entry.sourceSeat === mySeat,
          );
          const total = fromMe.reduce((sum, entry) => sum + entry.amount, 0);
          return (
            <View
              key={seat.seat}
              style={{ width: `${100 / columns}%`, height: `${100 / rows}%`, padding: 2 }}
            >
              <Pressable
                accessibilityRole="button"
                accessibilityLabel={seatLabel(state, seat, fromMe)}
                accessibilityHint="Shows their counters and commander damage"
                onPress={() => setOpenSeat(seat.seat)}
                style={[styles.tile, seat.elimination_reason ? styles.out : null]}
                testID={`tile-${seat.seat}`}
              >
                <Text numberOfLines={1}>
                  {seatName(seat)}
                  {state.active_seat === seat.seat ? ' (turn)' : ''}
                </Text>
                <Text style={styles.life}>{seat.life}</Text>
                {total > 0 ? <Text numberOfLines={1}>{total} from you</Text> : null}
                {seat.elimination_reason ? <Text numberOfLines={1}>Eliminated</Text> : null}
              </Pressable>
            </View>
          );
        })}
      </View>
      {me ? (
        <View style={styles.mine} testID="my-seat">
          <Text style={styles.name}>
            {seatName(me)} (you){state.active_seat === me.seat ? ' · your turn' : ''}
          </Text>
          <LifeControl
            key={me.seat}
            label={seatLabel(state, me, damageReceived(state, me.seat))}
            life={me.life}
            allowed={canChange}
            onChange={(delta) => onLifeChange?.(me.seat, delta)}
          />
          {me.elimination_reason ? (
            <Text>Eliminated: {REASON_LABEL[me.elimination_reason]}</Text>
          ) : null}
          {damageReceived(state, me.seat).map((entry) => (
            <Text key={entry.key}>
              {entry.from}: {entry.amount}
            </Text>
          ))}
          <AppButton label="My counters" onPress={() => setOpenSeat(me.seat)} />
        </View>
      ) : null}
      {opened ? (
        <DetailSheet state={state} seat={opened} onClose={() => setOpenSeat(null)} />
      ) : null}
    </View>
  );
}

const styles = StyleSheet.create({
  table: { flex: 1 },
  opponents: { flex: 1, flexDirection: 'row', flexWrap: 'wrap' },
  tile: {
    flex: 1,
    alignItems: 'center',
    justifyContent: 'center',
    overflow: 'hidden',
    borderWidth: 1,
    borderColor: '#9ca3af',
    borderRadius: 8,
  },
  out: { opacity: 0.5 },
  life: { fontSize: 28, fontWeight: '700' },
  // The same flex as the opponents: half of the table, whichever way the phone is held.
  mine: { flex: 1, alignItems: 'center', justifyContent: 'center', gap: 4, padding: 8 },
  name: { fontSize: 18, fontWeight: '600' },
  backdrop: { flex: 1, justifyContent: 'flex-end', backgroundColor: 'rgba(0,0,0,0.4)' },
  sheet: {
    maxHeight: '70%',
    backgroundColor: '#ffffff',
    borderTopLeftRadius: 16,
    borderTopRightRadius: 16,
    padding: 16,
    gap: 8,
  },
});
