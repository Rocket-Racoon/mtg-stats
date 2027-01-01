// S-6.2.5 (mobile): the lobby, live over the game socket.
import { FakeSocket, installFakeSocket, lobby, started, welcome } from './fake-socket';
import { json, mountApp, stubApi, unmountApp } from './app-harness';

jest.mock('expo-secure-store', () =>
  jest.requireActual<typeof import('./app-harness')>('./app-harness').createSecureStoreMock(),
);
jest.setTimeout(60000);

beforeEach(installFakeSocket);
afterEach(async () => {
  await unmountApp();
  jest.restoreAllMocks();
});

async function openLobby(state = lobby(['Ada', 'Bob']), seat = 2, role = 'player') {
  stubApi({
    '/api/v1/games/join': () =>
      json({
        game_id: 'g1',
        player_id: 'p2',
        seat,
        status: 'lobby',
        last_seq: state.last_seq,
        already_seated: false,
        guest_token: 'guest-token', // secrets-check: allow
        guest_token_expires_at: '2099-01-01T00:00:00Z',
      }),
  });
  const app = await mountApp('/join');
  await app.fireEvent.changeText(await app.screen.findByLabelText('Game code'), 'ABC234');
  await app.fireEvent.changeText(app.screen.getByLabelText('Display name'), 'Bob');
  await app.fireEvent.press(app.screen.getByRole('button', { name: 'Join as guest' }));
  await app.screen.findByTestId('game-screen');
  const socket = FakeSocket.instances[0]!;
  await app.lib.act(async () => {
    socket.open();
  });
  await app.lib.act(async () => {
    socket.receive(welcome(state, seat, role));
    socket.receive({ type: 'presence', connected: [{ player_id: 'p2', role, seat }] });
  });
  return { app, socket, state };
}

it('authenticates with the guest token and shows the roster', async () => {
  const { app, socket } = await openLobby();
  expect(socket.url).toBe('ws://localhost:8000/ws/games/g1');
  expect(socket.sent[0]).toEqual({ type: 'auth', token: 'guest-token' });
  expect(app.screen.getByText('Seat 1: Ada')).toBeTruthy();
  expect(app.screen.getByText('Seat 2: Bob (you)')).toBeTruthy();
  expect(app.screen.getByText('Guest')).toBeTruthy();
  expect(app.screen.getAllByText('No deck')).toHaveLength(2);
  expect(app.screen.getByText('● Connected')).toBeTruthy();
  expect(app.screen.getByText('○ Not connected')).toBeTruthy();
});

it('adds a player who joins without a refresh', async () => {
  const { app, socket, state } = await openLobby();
  await app.lib.act(async () => {
    socket.receive({
      type: 'event',
      event: {
        event_id: '00000000-0000-4000-9000-000000000001',
        game_id: 'g1',
        seq: state.last_seq + 1,
        type: 'seat_joined',
        payload: { seat: 3, player_id: 'p3', name: 'Cy' },
        actor: { kind: 'system', player_id: null },
        on_behalf_of_seat: null,
        ts: '2027-01-01T00:00:00.000Z',
        v: 1,
      },
    });
  });
  expect(app.screen.getByText('Seat 3: Cy')).toBeTruthy();
});

it('shows a non-host the settings read-only', async () => {
  const { app } = await openLobby();
  expect(app.screen.getByText('Starting life: 40')).toBeTruthy();
  expect(app.screen.queryByRole('button', { name: 'Save settings' })).toBeNull();
  expect(app.screen.queryByRole('button', { name: 'Remove Ada' })).toBeNull();
});

it('records settings_changed when the host saves', async () => {
  const { app, socket } = await openLobby(lobby(['Ada', 'Bob']), 2, 'host');
  await app.fireEvent.changeText(app.screen.getByLabelText('Starting life'), '30');
  await app.fireEvent.press(app.screen.getByRole('button', { name: '○ Strict mode' }));
  await app.fireEvent.press(app.screen.getByRole('button', { name: 'Save settings' }));
  expect(socket.submitted[0]).toMatchObject({
    type: 'settings_changed',
    payload: { starting_life: 30, trust_mode: 'strict' },
  });
  expect(app.screen.getByText('Starting life: 30')).toBeTruthy();
});

it('lets a guest leave after confirming', async () => {
  const { app, socket } = await openLobby();
  await app.fireEvent.press(app.screen.getByRole('button', { name: 'Leave' }));
  expect(socket.submitted).toHaveLength(0);
  await app.fireEvent.press(app.screen.getByRole('button', { name: 'Leave game' }));
  expect(socket.submitted[0]).toMatchObject({ type: 'seat_left', payload: { seat: 2 } });
  expect(app.screen.queryByText('Seat 2: Bob (you)')).toBeNull();
});

it('tells a removed player and offers to join another game', async () => {
  const { app, socket, state } = await openLobby();
  await app.lib.act(async () => {
    socket.receive({
      type: 'event',
      event: {
        event_id: '00000000-0000-4000-9000-000000000002',
        game_id: 'g1',
        seq: state.last_seq + 1,
        type: 'seat_left',
        payload: { seat: 2 },
        actor: { kind: 'system', player_id: null },
        on_behalf_of_seat: null,
        ts: '2027-01-01T00:00:00.000Z',
        v: 1,
      },
    });
  });
  expect(app.screen.getByText("You're no longer at this table.")).toBeTruthy();
  await app.fireEvent.press(app.screen.getByRole('button', { name: 'Join another game' }));
  expect(await app.screen.findByLabelText('Game code')).toBeTruthy();
});

it('moves to the personal table when the game is running', async () => {
  const { app } = await openLobby(started(['Ada', 'Bob']));
  expect(app.screen.getByTestId('personal-table')).toBeTruthy();
  expect(app.screen.getByLabelText('Ada, 40 life, active turn')).toBeTruthy();
});

it('sends one life_changed for my seat and shows it at once', async () => {
  const { app, socket } = await openLobby(started(['Ada', 'Bob']));
  for (let i = 0; i < 3; i += 1) {
    await app.fireEvent(app.screen.getByTestId('life-control'), 'accessibilityAction', {
      nativeEvent: { actionName: 'decrement' },
    });
  }
  await app.lib.waitFor(() => expect(socket.submitted).toHaveLength(1), { timeout: 5000 });
  expect(socket.submitted[0]).toMatchObject({
    type: 'life_changed',
    payload: { seat: 2, delta: -3 },
  });
  expect(app.screen.getByText('37')).toBeTruthy();
});

it('keeps a returning guest on the join form after their dead game, not on sign-in', async () => {
  stubApi();
  const app = await mountApp('/join/ABC234', (store) => {
    void store.setItemAsync(
      'mtgstats.guestSeats',
      JSON.stringify({
        ABC234: { gameId: 'g1', token: 'guest-token', expiresAt: '2099-01-01T00:00:00Z' }, // secrets-check: allow
      }),
    );
  });
  await app.screen.findByTestId('game-screen');
  await app.lib.act(async () => {
    FakeSocket.instances[0]!.open();
  });
  await app.lib.act(async () => {
    FakeSocket.instances[0]!.onclose?.({ code: 4404 });
  });
  await app.fireEvent.press(app.screen.getByRole('button', { name: 'Join another game' }));
  expect(await app.screen.findByLabelText('Game code')).toBeTruthy();
  expect(app.screen.getByLabelText('Display name')).toBeTruthy();
  expect(app.screen).toHavePathname('/join/ABC234');
});
