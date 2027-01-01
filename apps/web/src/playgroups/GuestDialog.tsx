import { useRef, useState, type FormEvent } from 'react';
import { ApiError, useAddGuest, useRenameGuest, type PlaygroupPlayer } from '@mtg-stats/api-client';
import { errorMessage, errorRequestId } from '../errors/message';
import { fieldErrorsFromDetails } from '../pages/auth/errors';
import { ConfirmDialog } from '../ui/ConfirmDialog';
import { TextField } from '../ui/TextField';
import { useMyPlayerStore } from './my-player-store';

/** The API's bound for `display_name`, counted in characters after trimming. */
const MAX_NAME = 32;

function nameError(name: string): string | null {
  const length = [...name].length;
  return length >= 1 && length <= MAX_NAME
    ? null
    : `Enter a name of 1 to ${String(MAX_NAME)} characters.`;
}

/** The error that belongs next to the name field, or null when it is about the whole request. */
function serverNameError(error: unknown): string | null {
  if (!(error instanceof ApiError)) return null;
  if (error.code === 'player_name_taken') return errorMessage(error);
  if (error.code === 'validation_error') {
    return fieldErrorsFromDetails(error)['display_name'] ?? null;
  }
  return null;
}

interface GuestDialogProps {
  playgroupId: string;
  /** The guest to rename, or null to add a new one. */
  guest: PlaygroupPlayer | null;
  onClose: () => void;
  /** Called with a sentence to announce once the API has saved. */
  onSaved: (notice: string) => void;
}

/** "Add guest" and "Rename guest" (S-2.3.1). Enter in the field submits; Escape cancels. */
export function GuestDialog({ playgroupId, guest, onClose, onSaved }: GuestDialogProps) {
  const add = useAddGuest(playgroupId);
  const rename = useRenameGuest(playgroupId);
  const setMyPlayerId = useMyPlayerStore((s) => s.setPlayerId);
  const [name, setName] = useState(guest?.display_name ?? '');
  const [invalid, setInvalid] = useState<string | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  const mutation = guest ? rename : add;
  const fieldError = invalid ?? serverNameError(mutation.error);
  const requestId = errorRequestId(mutation.error);
  const formError =
    mutation.isError && !serverNameError(mutation.error)
      ? `${errorMessage(mutation.error)}${requestId ? ` (request ${requestId})` : ''}`
      : null;

  const submit = () => {
    if (mutation.isPending) return;
    const trimmed = name.trim();
    const found = nameError(trimmed);
    setInvalid(found);
    if (found) {
      inputRef.current?.focus();
      return;
    }
    const onError = () => {
      inputRef.current?.focus();
    };
    if (guest) {
      rename.mutate(
        { playerId: guest.id, displayName: trimmed },
        {
          onSuccess: (saved) => {
            onSaved(`Renamed to ${saved.display_name}.`);
          },
          onError,
        },
      );
    } else {
      add.mutate(trimmed, {
        onSuccess: (saved) => {
          if (saved.created_by) setMyPlayerId(saved.created_by);
          onSaved(`Added ${saved.display_name} as a guest.`);
        },
        onError,
      });
    }
  };

  return (
    <ConfirmDialog
      title={guest ? `Rename ${guest.display_name}` : 'Add guest'}
      confirmLabel={guest ? 'Save name' : 'Add'}
      pending={mutation.isPending}
      error={formError}
      initialFocusRef={inputRef}
      onConfirm={submit}
      onCancel={onClose}
    >
      <form
        noValidate
        onSubmit={(event: FormEvent<HTMLFormElement>) => {
          event.preventDefault();
          submit();
        }}
      >
        {guest ? null : <p>A guest can be counted in games without signing up.</p>}
        <TextField
          ref={inputRef}
          id="guest-name"
          label="Guest name"
          autoComplete="off"
          value={name}
          error={fieldError}
          onChange={(event) => {
            setName(event.target.value);
            setInvalid(null);
            if (mutation.isError) mutation.reset();
          }}
        />
      </form>
    </ConfirmDialog>
  );
}
