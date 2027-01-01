import { ApiError, tooManyAttemptsMessage } from '@mtg-stats/api-client';
import { formErrorMessage } from '../auth/errors';

export interface JoinErrors {
  code?: string;
  name?: string;
  form?: string;
}

/** Where each API error is shown. Branches on `code`, never on `message`. */
export function joinErrors(error: unknown): JoinErrors {
  if (!(error instanceof ApiError)) return { form: formErrorMessage(error) };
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
      return { name: error.message }; // the envelope message, as on web
    case 'rate_limited':
      return { form: tooManyAttemptsMessage(error.retryAfter) };
    default:
      return { form: formErrorMessage(error) };
  }
}
