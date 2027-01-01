import { Navigate, Outlet, useLocation, useParams } from 'react-router';
import { findGuestSeat, useGuestSeats } from '../games/guest-seats';
import { useSession } from './session';
import { useSessionStore } from './store';
import { SIGN_IN_PATH } from './sign-in';

/**
 * Layout route guarding the protected pages (S-1.6.4). Reads only `status` from the session
 * interface: restoring shows a loading state (no redirect, so a reload never bounces a signed-in
 * user), signed out redirects to /sign-in?next=<where they wanted to go>, signed in renders the page.
 *
 * With `allowGuestSeat` a signed-out visitor also gets the page when this device holds a guest
 * seat in the route's `:gameId` (S-6.2.2).
 */
export function RequireSession({ allowGuestSeat = false }: { allowGuestSeat?: boolean }) {
  const { status } = useSession();
  const { pathname, search, hash } = useLocation();
  const reason = useSessionStore((s) => s.signOutReason);
  const { gameId } = useParams();
  const hasGuestSeat = useGuestSeats(
    (s) => allowGuestSeat && findGuestSeat(s.seats, gameId) !== undefined,
  );

  if (pathname === SIGN_IN_PATH) return <Outlet />; // safety net: never redirect to ourselves
  if (status === 'restoring') {
    // No aria-busy: it would suppress the live region's announcement.
    return (
      <div role="status" aria-label="Loading page">
        Loading…
      </div>
    );
  }
  if (status === 'signed_out' && !hasGuestSeat) {
    // The user chose to sign out (here or in another tab): plain /sign-in, never `next`, so the
    // next person at this browser doesn't land on the previous user's page.
    if (reason === 'user') return <Navigate replace to={SIGN_IN_PATH} />;
    // "/" is legal in a query, so keep it literal (AC1: /sign-in?next=/decks). & # + ? = and the
    // rest stay encoded, so the URLSearchParams round trip is exact.
    const next = encodeURIComponent(pathname + search + hash).replaceAll('%2F', '/');
    return <Navigate replace to={`${SIGN_IN_PATH}?next=${next}`} />;
  }
  return <Outlet />;
}
