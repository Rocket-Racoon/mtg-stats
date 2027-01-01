// S-6.2.2 (mobile): join by short code, as a signed-in user or as a guest.
import { installFakeSocket } from './fake-socket';
import { failure, json, mountApp, stubApi, tokens, unmountApp, LOGIN } from './app-harness';

jest.mock('expo-secure-store', () =>
  jest.requireActual<typeof import('./app-harness')>('./app-harness').createSecureStoreMock(),
);
jest.setTimeout(60000);

beforeEach(installFakeSocket);
afterEach(async () => {
  await unmountApp();
  jest.restoreAllMocks();
});

const JOIN = '/api/v1/games/join';
const joined = (extra: object = {}) =>
  json({
    game_id: 'g1',
    player_id: 'p1',
    seat: 2,
    status: 'lobby',
    last_seq: 3,
    already_seated: false,
    ...extra,
  });

describe('joining as a guest (signed out)', () => {
  it('joins with a code and a display name and keeps the guest token in secure store', async () => {
    const api = stubApi({
      [JOIN]: () =>
        joined({ guest_token: 'guest-token', guest_token_expires_at: '2099-01-01T00:00:00Z' }), // secrets-check: allow
    });
    const app = await mountApp('/join');
    await app.fireEvent.changeText(await app.screen.findByLabelText('Game code'), 'ab c234');
    await app.fireEvent.changeText(app.screen.getByLabelText('Display name'), ' Bob ');
    await app.fireEvent.press(app.screen.getByRole('button', { name: 'Join as guest' }));

    expect(await app.screen.findByTestId('game-screen')).toBeTruthy();
    expect(api.to(JOIN)[0]!.body).toEqual({ code: 'ABC234', display_name: 'Bob' });
    const stored = app.secureStore.setItemAsync.mock.calls.find(([k]) => k.includes('guest'));
    expect(JSON.parse(stored![1]).ABC234.token).toBe('guest-token');
  });

  it('is offered from sign-in after a join link, with the code filled in', async () => {
    stubApi();
    const app = await mountApp('/join/ABC234');
    await app.fireEvent.press(
      await app.screen.findByRole('button', { name: 'Join a game as a guest' }),
    );
    expect(await app.screen.findByLabelText('Display name')).toBeTruthy();
    expect(app.screen.getByLabelText('Game code').props.value).toBe('ABC234');
  });

  it.each([
    ['invalid_code', 404, null, 'Code not valid'],
    ['spectate_only', 409, { reason: 'table_full' }, /This table is full/],
    ['spectate_only', 409, { reason: 'game_started' }, /already started/],
    ['player_name_taken', 409, null, /already used in this playgroup/],
    ['rate_limited', 429, null, /Too many/i],
  ])('shows a message for %s', async (code, status, details, message) => {
    stubApi({ [JOIN]: () => failure(status, code, 'server text', {}, details) });
    const app = await mountApp('/join');
    await app.fireEvent.changeText(await app.screen.findByLabelText('Game code'), 'ABC234');
    await app.fireEvent.changeText(app.screen.getByLabelText('Display name'), 'Bob');
    await app.fireEvent.press(app.screen.getByRole('button', { name: 'Join as guest' }));
    expect(await app.screen.findByText(message)).toBeTruthy();
  });
});

describe('joining while signed in', () => {
  it('sends only the code and shows the seat', async () => {
    const api = stubApi({ [LOGIN]: () => tokens(), [JOIN]: () => joined() });
    const app = await mountApp('/sign-in');
    await app.fireEvent.changeText(await app.screen.findByLabelText('Username'), 'ada');
    await app.fireEvent.changeText(app.screen.getByLabelText('Password'), 'correct horse battery');
    await app.fireEvent.press(app.screen.getByRole('button', { name: 'Sign in' }));
    await app.fireEvent.press(await app.screen.findByRole('button', { name: 'Join a game' }));
    await app.fireEvent.changeText(await app.screen.findByLabelText('Game code'), 'abc234');
    expect(app.screen.queryByLabelText('Display name')).toBeNull();
    await app.fireEvent.press(app.screen.getByRole('button', { name: 'Join game' }));

    expect(await app.screen.findByTestId('game-screen')).toBeTruthy();
    expect(api.to(JOIN)[0]!.body).toEqual({ code: 'ABC234' });
    expect(api.to(JOIN)[0]!.headers.get('authorization')).toBe('Bearer access-token-1');
  });
});
