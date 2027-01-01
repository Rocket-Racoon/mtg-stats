import { useRef, useState, type FormEvent } from 'react';
import {
  useCreatePlaygroupInvite,
  usePlaygroupInvites,
  useRevokePlaygroupInvite,
  type Invite,
  type InviteCreated,
} from '@mtg-stats/api-client';
import { errorMessage, errorRequestId } from '../errors/message';
import { ConfirmDialog } from '../ui/ConfirmDialog';
import { TextField } from '../ui/TextField';

/** The API's bounds for `InviteCreate`. */
const MAX_USES = 20;
const MAX_DAYS = 30;

const STATUS_LABEL: Record<Invite['status'], string> = {
  active: 'Active',
  used: 'Used up',
  expired: 'Expired',
  revoked: 'Revoked',
};

const formatDate = (iso: string) =>
  new Date(iso).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' });

function wholeNumber(raw: string, max: number): number | null {
  const value = Number(raw);
  return Number.isInteger(value) && value >= 1 && value <= max ? value : null;
}

function failureText(error: unknown): string {
  const requestId = errorRequestId(error);
  return `${errorMessage(error)}${requestId ? ` (request ${requestId})` : ''}`;
}

/**
 * Invite links for one playgroup (S-2.4.2): create, copy, list, revoke. Mounted only for the
 * owner and admins (the `invites.manage` slot). The link comes from the server, is shown only
 * right after creation and lives only in this component's state.
 */
export function InvitePanel({ playgroupId }: { playgroupId: string }) {
  const invites = usePlaygroupInvites(playgroupId);
  const create = useCreatePlaygroupInvite(playgroupId);
  const revoke = useRevokePlaygroupInvite(playgroupId);
  const [uses, setUses] = useState('1');
  const [days, setDays] = useState('7');
  const [errors, setErrors] = useState<{ uses?: string; days?: string }>({});
  const [created, setCreated] = useState<InviteCreated | null>(null);
  const [revoking, setRevoking] = useState<Invite | null>(null);
  const [notice, setNotice] = useState('');
  const noticeRef = useRef<HTMLParagraphElement>(null);
  const returnFocus = useRef<HTMLElement | null>(null);

  const onSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (create.isPending) return;
    const maxUses = wholeNumber(uses, MAX_USES);
    const expiresInDays = wholeNumber(days, MAX_DAYS);
    const found: typeof errors = {};
    if (maxUses === null) found.uses = `Enter a whole number from 1 to ${String(MAX_USES)}.`;
    if (expiresInDays === null) found.days = `Enter a whole number from 1 to ${String(MAX_DAYS)}.`;
    setErrors(found);
    if (maxUses === null || expiresInDays === null) {
      document.getElementById(maxUses === null ? 'invite-uses' : 'invite-days')?.focus();
      return;
    }
    setNotice('');
    setCreated(null);
    create.mutate(
      { max_uses: maxUses, expires_in_days: expiresInDays },
      {
        onSuccess: (invite) => {
          setCreated(invite);
          setNotice('Invite link created.');
        },
      },
    );
  };

  const copy = async (url: string) => {
    try {
      await navigator.clipboard.writeText(url);
      setNotice('Link copied.');
    } catch {
      // No clipboard (insecure origin or permission denied): select it for a manual copy.
      const field = document.getElementById('invite-link');
      if (field instanceof HTMLInputElement) {
        field.focus();
        field.select();
      }
      setNotice('Could not copy. The link is selected: copy it yourself.');
    }
  };

  const askRevoke = (invite: Invite) => {
    revoke.reset();
    returnFocus.current = null;
    setRevoking(invite);
  };

  const confirmRevoke = (invite: Invite) => {
    revoke.mutate(invite.id, {
      onSuccess: () => {
        // The Revoke button disappears with the new status, so focus goes to the notice.
        returnFocus.current = noticeRef.current;
        setRevoking((current) => (current?.id === invite.id ? null : current));
        setCreated((current) => (current?.id === invite.id ? null : current));
        setNotice('Invite revoked.');
      },
    });
  };

  const items = invites.data?.pages.flatMap((page) => page.items) ?? [];

  return (
    <div className="invite-panel">
      <form onSubmit={onSubmit} noValidate>
        <TextField
          id="invite-uses"
          label={`Number of uses (1 to ${String(MAX_USES)})`}
          type="number"
          min={1}
          max={MAX_USES}
          value={uses}
          error={errors.uses ?? null}
          onChange={(event) => {
            setUses(event.target.value);
          }}
        />
        <TextField
          id="invite-days"
          label={`Expires in days (1 to ${String(MAX_DAYS)})`}
          type="number"
          min={1}
          max={MAX_DAYS}
          value={days}
          error={errors.days ?? null}
          onChange={(event) => {
            setDays(event.target.value);
          }}
        />
        {create.isError ? (
          <p role="alert" className="form-error">
            {failureText(create.error)}
          </p>
        ) : null}
        <button type="submit" aria-disabled={create.isPending}>
          {create.isPending ? 'Creating…' : 'Create invite link'}
        </button>
      </form>

      {created ? (
        <div>
          <TextField
            id="invite-link"
            label="Invite link"
            readOnly
            value={created.url}
            onFocus={(event) => {
              event.target.select();
            }}
          />
          <button
            type="button"
            onClick={() => {
              void copy(created.url);
            }}
          >
            Copy link
          </button>
          <p>Copy it now: the link cannot be shown again.</p>
        </div>
      ) : null}

      <p ref={noticeRef} role="status" tabIndex={-1}>
        {notice}
      </p>

      {invites.isError ? (
        <p role="alert">
          {failureText(invites.error)}{' '}
          <button
            type="button"
            onClick={() => {
              void (invites.isFetchNextPageError ? invites.fetchNextPage() : invites.refetch());
            }}
          >
            Retry
          </button>
        </p>
      ) : null}
      {invites.data ? (
        items.length === 0 ? (
          <p>No invites yet.</p>
        ) : (
          <ul className="invite-list" aria-label="Invites">
            {items.map((invite) => (
              <li key={invite.id}>
                <span>
                  <strong>{STATUS_LABEL[invite.status]}</strong>. Created{' '}
                  {formatDate(invite.created_at)}. Used {invite.use_count} of {invite.max_uses}.
                  Expires {formatDate(invite.expires_at)}.
                </span>
                {invite.status === 'active' ? (
                  <button
                    type="button"
                    aria-label={`Revoke invite created ${formatDate(invite.created_at)}`}
                    onClick={() => {
                      askRevoke(invite);
                    }}
                  >
                    Revoke
                  </button>
                ) : null}
              </li>
            ))}
          </ul>
        )
      ) : invites.isError ? null : (
        <p>Loading invites…</p>
      )}
      {invites.hasNextPage ? (
        <button
          type="button"
          aria-disabled={invites.isFetchingNextPage}
          onClick={() => {
            if (!invites.isFetchingNextPage) void invites.fetchNextPage();
          }}
        >
          Show older invites
        </button>
      ) : null}

      {revoking ? (
        <ConfirmDialog
          title="Revoke this invite?"
          confirmLabel="Revoke invite"
          pending={revoke.isPending}
          error={revoke.isError ? failureText(revoke.error) : null}
          returnFocusRef={returnFocus}
          onConfirm={() => {
            confirmRevoke(revoking);
          }}
          onCancel={() => {
            setRevoking(null);
          }}
        >
          <p>
            The link created {formatDate(revoking.created_at)} will stop working. People who already
            joined stay in the playgroup.
          </p>
        </ConfirmDialog>
      ) : null}
    </div>
  );
}
