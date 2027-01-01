import { useEffect, useRef, useState, type FormEvent } from 'react';
import { Link, useNavigate, useParams } from 'react-router';
import { ApiError, useJoinGame, type JoinedGame } from '@mtg-stats/api-client';
import { errorMessage } from '../errors/message';
import { isUnexpired, useGuestSeats } from '../games/guest-seats';
import { LiveLobby } from '../games/LiveLobby';
import { tooManyAttemptsMessage } from '../session/rate-limit';
import { useSession } from '../session/session';
import { SIGN_IN_PATH } from '../session/sign-in';
import { requireValue, validateDisplayName } from '../session/validation';
import { OpenInAppButton } from '../ui/OpenInAppButton';
import { TextField } from '../ui/TextField';

/** Codes are case-insensitive, and people type them with spaces. */
function normalizeCode(value: string): string {
  return value.replace(/\s+/g, '').toUpperCase();
}

const WEEK_MS = 7 * 24 * 60 * 60 * 1000;

interface FormErrors {
  code?: string | null;
  name?: string | null;
  form?: string | null;
}

/** Where each API error is shown. Branches on `code`, never on `message`. */
function joinErrors(error: unknown): FormErrors {
  if (!(error instanceof ApiError)) return { form: errorMessage(error) };
  switch (error.code) {
    case 'invalid_code':
      return { code: 'Code not valid' };
    case 'spectate_only':
      return {
        form: `${
          error.details?.reason === 'table_full'
            ? 'This table is full.'
            : 'This game has already started.'
        } Watching a game isn't available yet.`,
      };
    case 'player_name_taken':
      return { name: 'That name is already used in this playgroup. Choose another.' };
    case 'display_name_required':
    case 'invalid_display_name':
      return { name: error.message };
    case 'rate_limited':
      return { form: tooManyAttemptsMessage(error.retryAfter) };
    default:
      return { form: errorMessage(error) };
  }
}

function JoinForm({
  initialCode,
  asGuest,
  restoring,
  onJoined,
  onUseGuestSeat,
}: {
  initialCode: string;
  asGuest: boolean;
  restoring: boolean;
  onJoined: (code: string, joined: JoinedGame) => void;
  onUseGuestSeat: (code: string) => void;
}) {
  const join = useJoinGame();
  const [code, setCode] = useState(initialCode);
  const [name, setName] = useState('');
  const [errors, setErrors] = useState<FormErrors>({});
  const codeRef = useRef<HTMLInputElement>(null);
  const nameRef = useRef<HTMLInputElement>(null);
  /** This device's guest seat for the typed code. */
  const savedSeat = useGuestSeats((s) => s.seats[normalizeCode(code)]);
  const hasSavedSeat = savedSeat !== undefined && isUnexpired(savedSeat);

  const show = (found: FormErrors) => {
    setErrors(found);
    if (found.code) codeRef.current?.focus();
    else if (found.name) nameRef.current?.focus();
  };

  const onSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    // While the session restores, a user would be joined as a guest.
    if (join.isPending || restoring) return;
    const wanted = normalizeCode(code);
    // Joining again would need a new name and take a second seat.
    if (asGuest && hasSavedSeat) {
      onUseGuestSeat(wanted);
      return;
    }
    const found: FormErrors = {
      code: requireValue('Game code', wanted),
      name: asGuest ? validateDisplayName(name) : null,
    };
    if (found.code || found.name) {
      show(found);
      return;
    }
    setErrors({});
    join.mutate(asGuest ? { code: wanted, display_name: name.trim() } : { code: wanted }, {
      onSuccess: (joined) => {
        onJoined(wanted, joined);
      },
      onError: (error) => {
        show(joinErrors(error));
      },
    });
  };

  return (
    <>
      <form onSubmit={onSubmit} noValidate>
        {errors.form ? (
          <p role="alert" className="form-error">
            {errors.form}
          </p>
        ) : null}
        <TextField
          ref={codeRef}
          id="code"
          name="code"
          label="Game code"
          autoComplete="off"
          autoCapitalize="characters"
          spellCheck={false}
          value={code}
          error={errors.code ?? null}
          onChange={(event) => {
            setCode(event.target.value);
          }}
        />
        {asGuest ? (
          <TextField
            ref={nameRef}
            id="display_name"
            name="display_name"
            label="Display name"
            autoComplete="nickname"
            value={name}
            error={errors.name ?? null}
            onChange={(event) => {
              setName(event.target.value);
            }}
          />
        ) : errors.name ? (
          <p role="alert" className="form-error">
            {errors.name}
          </p>
        ) : null}
        {!asGuest && hasSavedSeat ? (
          <div>
            <p>
              This device has a guest seat in this game. Joining takes a second seat under your
              account.
            </p>
            <button
              type="button"
              onClick={() => {
                onUseGuestSeat(normalizeCode(code));
              }}
            >
              Continue as guest
            </button>
          </div>
        ) : null}
        {restoring ? <p role="status">Restoring your session…</p> : null}
        <button type="submit" disabled={join.isPending || restoring}>
          {join.isPending ? 'Joining…' : asGuest ? 'Join as guest' : 'Join game'}
        </button>
      </form>
      {asGuest && !restoring ? (
        <p>
          <Link
            to={`${SIGN_IN_PATH}?next=${encodeURIComponent(
              initialCode ? `/join/${encodeURIComponent(initialCode)}` : '/join',
            )}`}
          >
            Have an account? Sign in to join with it
          </Link>
        </p>
      ) : null}
    </>
  );
}

/**
 * `/join` and `/join/:code` (S-6.2.2), public. A signed-in user takes a seat under their own
 * account; anyone else joins as a guest with a display name. Then the live lobby is shown here:
 * the lobby route needs a playgroup, which a guest or non-member has no access to.
 */
export function JoinGamePage() {
  const value = useParams()['*'] ?? '';
  const code = normalizeCode(value);
  const { status } = useSession();
  const navigate = useNavigate();
  const guestSeat = useGuestSeats((s) => s.seats[code]);
  const saveSeat = useGuestSeats((s) => s.save);
  const forgetSeat = useGuestSeats((s) => s.forget);
  const [userSeat, setUserSeat] = useState<{ code: string; gameId: string } | null>(null);

  useEffect(() => {
    document.title = 'Join · MTG Stats';
  }, []);

  /** The code a signed-in user chose to keep playing as this device's guest. */
  const [guestChoice, setGuestChoice] = useState<string | null>(null);

  const signedIn = status === 'signed_in';
  const asGuest = status === 'signed_out' || (signedIn && guestChoice === code);
  const seat = asGuest
    ? guestSeat
    : signedIn && userSeat?.code === code
      ? { gameId: userSeat.gameId, token: undefined }
      : null;

  const openGuestSeat = (wanted: string) => {
    setGuestChoice(wanted);
    void navigate(`/join/${encodeURIComponent(wanted)}`, { replace: true });
  };

  const onJoined = (joinedCode: string, joined: JoinedGame) => {
    if (joined.guest_token) {
      saveSeat(joinedCode, {
        gameId: joined.game_id,
        token: joined.guest_token,
        expiresAt: joined.guest_token_expires_at ?? new Date(Date.now() + WEEK_MS).toISOString(),
      });
    } else {
      setUserSeat({ code: joinedCode, gameId: joined.game_id });
    }
    void navigate(`/join/${encodeURIComponent(joinedCode)}`, { replace: true });
  };

  const leave = () => {
    forgetSeat(code);
    setUserSeat(null);
    setGuestChoice(null);
    void navigate('/join');
  };

  return (
    <section aria-labelledby="page-title" className="auth-page">
      <h2 id="page-title">Join</h2>
      {seat ? (
        <LiveLobby
          key={seat.gameId}
          gameId={seat.gameId}
          guestToken={seat.token}
          code={code}
          onLeave={leave}
          onRemoveSeat={seat.token ? leave : undefined}
        />
      ) : (
        <JoinForm
          key={code}
          initialCode={code}
          asGuest={!signedIn}
          restoring={status === 'restoring'}
          onJoined={onJoined}
          onUseGuestSeat={openGuestSeat}
        />
      )}
      {signedIn ? (
        <p>
          <Link to="/">Go to the home page</Link>
        </p>
      ) : null}
      <OpenInAppButton kind="join" value={value} />
    </section>
  );
}
