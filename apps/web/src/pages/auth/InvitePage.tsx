import { useEffect, useState, type FormEvent, type ReactNode } from 'react';
import { Link, useNavigate, useParams } from 'react-router';
import {
  ApiError,
  useDeadInviteMembership,
  useInvitePreview,
  useJoinWithInvite,
  useRegister,
  type InviteJoinResult,
} from '@mtg-stats/api-client';
import { errorMessage } from '../../errors/message';
import { useActivePlaygroupStore } from '../../playgroups/active-store';
import { useSession } from '../../session/session';
import { tooManyAttemptsMessage } from '../../session/rate-limit';
import { useSessionStore } from '../../session/store';
import { SIGN_IN_PATH } from '../../session/sign-in';
import {
  validateDisplayName,
  validateEmail,
  validatePassword,
  validateUsername,
} from '../../session/validation';
import { OpenInAppButton } from '../../ui/OpenInAppButton';
import { TextField } from '../../ui/TextField';
import { INVITE_INVALID_MESSAGE, SOMETHING_WENT_WRONG, fieldErrorsFromDetails } from './errors';

const FIELDS = ['username', 'display_name', 'password', 'email'] as const;
type Field = (typeof FIELDS)[number];
type Errors = Partial<Record<Field, string>>;

function isInviteGone(error: unknown): boolean {
  return (
    error instanceof ApiError && (error.status === 410 || error.code === 'invite_no_longer_valid')
  );
}

/** Makes the joined playgroup the active one and moves focus to the heading. */
function useJoinedPlaygroup(playgroupId: string | undefined) {
  const setActive = useActivePlaygroupStore((s) => s.setActive);
  useEffect(() => {
    if (!playgroupId) return;
    setActive(playgroupId);
    document.getElementById('page-title')?.focus();
  }, [playgroupId, setActive]);
}

function InviteSection({ children }: { children: ReactNode }) {
  return (
    <section aria-labelledby="page-title" className="auth-page">
      <h2 id="page-title" tabIndex={-1}>
        Invite
      </h2>
      {children}
    </section>
  );
}

function InvalidInvite() {
  return (
    <InviteSection>
      <p role="alert">{INVITE_INVALID_MESSAGE}</p>
    </InviteSection>
  );
}

function JoinedView({ result, token }: { result: InviteJoinResult; token: string }) {
  const { name, id } = result.playgroup;
  return (
    <InviteSection>
      <p role="status">
        {result.already_member ? `You're already in ${name}.` : `You joined ${name}.`}
      </p>
      <p>
        <Link to={`/playgroups/${id}`}>Go to {name}</Link>
      </p>
      <OpenInAppButton kind="invite" value={token} />
    </InviteSection>
  );
}

/** A signed-in visitor on a dead link: a member still hears "You're already in <P>". */
function DeadInviteForMember({ token }: { token: string }) {
  const membership = useDeadInviteMembership(token);
  useJoinedPlaygroup(membership.data?.playgroup.id);
  if (membership.data) return <JoinedView result={membership.data} token={token} />;
  if (!membership.isError) {
    return (
      <InviteSection>
        <p role="status">Loading invite…</p>
      </InviteSection>
    );
  }
  if (isInviteGone(membership.error)) return <InvalidInvite />;
  return (
    <InviteSection>
      <p role="alert">{errorMessage(membership.error)}</p>
      <button
        type="button"
        onClick={() => {
          void membership.refetch();
        }}
      >
        Retry
      </button>
    </InviteSection>
  );
}

/**
 * `/invite/:token`: who invited you and "Open in app". A signed-out visitor gets the
 * registration form (S-2.1.6) and a way to sign in first; a signed-in user confirms
 * "Join <playgroup>" (S-2.4.2).
 */
export function InvitePage() {
  const token = useParams()['*'] ?? '';
  const preview = useInvitePreview(token);
  const register = useRegister();
  const navigate = useNavigate();
  const { status } = useSession();
  const restoring = status === 'restoring';
  // A successful registration signs in before it navigates away: keep showing the form then.
  const signedIn = status === 'signed_in' && !register.isPending && !register.isSuccess;
  const join = useJoinWithInvite();
  const previewGone = preview.isError && isInviteGone(preview.error);
  const joinedId = join.data?.playgroup.id;
  const [values, setValues] = useState<Record<Field, string>>({
    username: '',
    display_name: '',
    password: '',
    email: '',
  });
  const [errors, setErrors] = useState<Errors>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [gone, setGone] = useState(false);

  useEffect(() => {
    document.title = 'Invite · MTG Stats';
  }, []);

  useEffect(() => {
    if (gone) document.getElementById('page-title')?.focus();
  }, [gone]);

  useJoinedPlaygroup(joinedId);

  const set = (field: Field) => (value: string) => {
    setValues((current) => ({ ...current, [field]: value }));
  };

  const focusFirst = (found: Errors) => {
    const first = FIELDS.find((field) => found[field]);
    if (first) document.getElementById(first)?.focus();
  };

  const onSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    // Registering while the startup restore runs would let a late refresh undo the new session.
    if (register.isPending || restoring) return;
    const found: Errors = {};
    const checks: Record<Field, string | null> = {
      username: validateUsername(values.username),
      display_name: validateDisplayName(values.display_name),
      password: validatePassword(values.password),
      email: validateEmail(values.email),
    };
    for (const field of FIELDS) {
      const message = checks[field];
      if (message) found[field] = message;
    }
    setErrors(found);
    setFormError(null);
    if (Object.keys(found).length > 0) {
      focusFirst(found);
      return;
    }
    register.mutate(
      {
        invite_token: token,
        username: values.username,
        display_name: values.display_name.trim(),
        password: values.password,
        email: values.email.trim(),
      },
      {
        onSuccess: (tokens) => {
          useSessionStore.getState().signIn(tokens.access_token);
          void navigate('/', { replace: true });
        },
        onError: (error) => {
          if (isInviteGone(error)) {
            setGone(true);
            return;
          }
          const failed: Errors = {};
          let message: string | null = SOMETHING_WENT_WRONG;
          if (error instanceof ApiError) {
            if (error.status === 429) {
              message = tooManyAttemptsMessage(error.retryAfter);
            } else if (error.code === 'username_taken') {
              failed.username = error.message;
              message = null;
            } else if (error.status === 422) {
              const mapped = fieldErrorsFromDetails(error);
              for (const field of FIELDS) {
                const text = mapped[field];
                if (text) failed[field] = text;
              }
              if (Object.keys(failed).length > 0) message = null;
            }
          }
          setErrors(failed);
          setFormError(message);
          focusFirst(failed);
        },
      },
    );
  };

  const heading = (
    <h2 id="page-title" tabIndex={-1}>
      Invite
    </h2>
  );

  // First: once joined, a single-use invite previews as gone, which must not replace the answer.
  if (signedIn && join.data) return <JoinedView result={join.data} token={token} />;

  const joinGone = join.isError && isInviteGone(join.error);

  if (signedIn && previewGone) return <DeadInviteForMember token={token} />;

  if (gone || joinGone || previewGone) return <InvalidInvite />;

  if (preview.isError) {
    return (
      <section aria-labelledby="page-title" className="auth-page">
        {heading}
        <p role="alert">{SOMETHING_WENT_WRONG}</p>
        <button
          type="button"
          disabled={preview.isFetching}
          onClick={() => {
            void preview.refetch();
          }}
        >
          {preview.isFetching ? 'Retrying…' : 'Retry'}
        </button>
        <OpenInAppButton kind="invite" value={token} />
      </section>
    );
  }

  if (!preview.data) {
    return (
      <section aria-labelledby="page-title" className="auth-page">
        {heading}
        <p role="status">Loading invite…</p>
        <OpenInAppButton kind="invite" value={token} />
      </section>
    );
  }

  const { inviter_display_name: inviter, playgroup_name: playgroupName } = preview.data;
  const invitation = (
    <p>
      {inviter} invited you to join {playgroupName ?? 'their playgroup'}.
    </p>
  );

  if (signedIn) {
    return (
      <section aria-labelledby="page-title" className="auth-page">
        {heading}
        {invitation}
        {playgroupName ? (
          <>
            {join.isError ? (
              <p role="alert" className="form-error">
                {errorMessage(join.error)}
              </p>
            ) : null}
            <button
              type="button"
              aria-disabled={join.isPending}
              onClick={() => {
                if (!join.isPending) join.mutate(token);
              }}
            >
              {join.isPending ? 'Joining…' : `Join ${playgroupName}`}
            </button>
          </>
        ) : (
          <p>
            This invite is for creating a new account, and you are already signed in.{' '}
            <Link to="/">Go to the home page</Link>
          </p>
        )}
        <OpenInAppButton kind="invite" value={token} />
      </section>
    );
  }

  return (
    <section aria-labelledby="page-title" className="auth-page">
      {heading}
      {invitation}
      {playgroupName && !restoring ? (
        <p>
          <Link
            to={`${SIGN_IN_PATH}?next=${encodeURIComponent(`/invite/${encodeURIComponent(token)}`)}`}
          >
            Already have an account? Sign in to accept
          </Link>
        </p>
      ) : null}
      <form onSubmit={onSubmit} noValidate>
        {formError ? (
          <p id="form-error" role="alert" className="form-error">
            {formError}
          </p>
        ) : null}
        <TextField
          id="username"
          name="username"
          label="Username"
          autoComplete="username"
          autoCapitalize="none"
          spellCheck={false}
          value={values.username}
          error={errors.username ?? null}
          onChange={(event) => {
            set('username')(event.target.value);
          }}
        />
        <TextField
          id="display_name"
          name="display_name"
          label="Display name"
          autoComplete="nickname"
          value={values.display_name}
          error={errors.display_name ?? null}
          onChange={(event) => {
            set('display_name')(event.target.value);
          }}
        />
        <TextField
          id="password"
          name="password"
          label="Password"
          type="password"
          autoComplete="new-password"
          value={values.password}
          error={errors.password ?? null}
          onChange={(event) => {
            set('password')(event.target.value);
          }}
        />
        <TextField
          id="email"
          name="email"
          label="Email (optional)"
          type="email"
          autoComplete="email"
          value={values.email}
          error={errors.email ?? null}
          onChange={(event) => {
            set('email')(event.target.value);
          }}
        />
        {restoring ? <p role="status">Restoring your session…</p> : null}
        <button type="submit" disabled={register.isPending || restoring}>
          Create account
        </button>
      </form>
      <OpenInAppButton kind="invite" value={token} />
    </section>
  );
}
