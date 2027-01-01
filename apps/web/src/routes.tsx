import { Link, type RouteObject } from 'react-router';
import { App } from './App';
import { AboutPage } from './pages/About';
import { RouteErrorFallback } from './errors/RouteErrorFallback';
import { RootLayout } from './RootLayout';
import { PublicLayout } from './PublicLayout';
import { TableLayout } from './TableLayout';
import { HomePage } from './pages/Home';
import { NotFoundPage } from './pages/NotFound';
import { PlaceholderPage } from './pages/Placeholder';
import { InvitePage } from './pages/auth/InvitePage';
import { SignInPage } from './pages/auth/SignInPage';
import { AccountPage } from './pages/AccountPage';
import { GameLobbyPage } from './pages/GameLobbyPage';
import { GameTablePage } from './pages/GameTablePage';
import { JoinGamePage } from './pages/JoinGamePage';
import { JoinWithInvitePage } from './pages/JoinWithInvitePage';
import { PlaygroupHomePage } from './pages/PlaygroupHomePage';
import { PlaygroupsPage } from './pages/PlaygroupsPage';
import { SharedLinkPage } from './pages/SharedLinkPage';
import { RequireSession } from './session/RequireSession';
import { SIGN_IN_PATH } from './session/sign-in';

/** The route table, shared by the browser router and tests (createMemoryRouter). */
export const routes: RouteObject[] = [
  // Pathless root above both shells: owns focus-on-navigation across layout switches and the root
  // errorElement (render errors in routes). The providers wrap RouterProvider in main.tsx.
  {
    errorElement: <RouteErrorFallback />,
    element: <RootLayout />,
    children: [
      // Public shell: no navigation, but the same footer (S-1.6.6). Nothing here is guarded; the
      // paths must match PUBLIC_PATHS (session/session-guard.test.tsx enforces it). Sign-in and the
      // invite (S-2.1.6) and join (S-6.2.2, also `/join` itself) pages are real; the reset page is a
      // placeholder until S-2.1.9, with the "Open in app" button from S-1.6.7.
      {
        element: <PublicLayout />,
        children: [
          { path: SIGN_IN_PATH, element: <SignInPage /> },
          { path: '/invite/*', element: <InvitePage /> },
          { path: '/reset/*', element: <SharedLinkPage kind="reset" title="Reset password" /> },
          { path: '/join/*', element: <JoinGamePage /> },
        ],
      },
      // The live table (S-6.4.1) has its own full-window shell, behind the same guard. The route
      // without a playgroup is for joiners by code (S-6.2.2), guests included.
      {
        element: <TableLayout />,
        children: [
          {
            element: <RequireSession />,
            children: [
              {
                path: '/playgroups/:playgroupId/games/:gameId/table',
                element: <GameTablePage />,
              },
            ],
          },
          {
            element: <RequireSession allowGuestSeat />,
            children: [{ path: '/games/:gameId/table', element: <GameTablePage /> }],
          },
        ],
      },
      {
        path: '/',
        element: <App />,
        children: [
          // /about is intentionally under the App shell and PUBLIC: it sits outside RequireSession
          // so the legal notice is reachable signed out.
          { path: 'about', element: <AboutPage /> },
          // Everything else is behind the guard. The catch-all is protected on purpose: a
          // signed-out visitor is sent to sign-in for any unknown path, so a 404 versus a redirect
          // never reveals which private paths exist.
          {
            element: <RequireSession />,
            children: [
              { index: true, element: <HomePage /> },
              { path: 'playgroups', element: <PlaygroupsPage /> },
              // "I have an invite" (S-2.4.5); a static segment, so it wins over :playgroupId.
              { path: 'playgroups/join', element: <JoinWithInvitePage /> },
              { path: 'playgroups/:playgroupId', element: <PlaygroupHomePage /> },
              { path: 'playgroups/:playgroupId/games/:gameId', element: <GameLobbyPage /> },
              {
                path: 'games',
                element: (
                  <PlaceholderPage title="Games">
                    <p>
                      <Link to="/join">Join a game with a code</Link>
                    </p>
                  </PlaceholderPage>
                ),
              },
              { path: 'decks', element: <PlaceholderPage title="Decks" /> },
              { path: 'stats', element: <PlaceholderPage title="Stats" /> },
              { path: 'collection', element: <PlaceholderPage title="Collection" /> },
              { path: 'leagues', element: <PlaceholderPage title="Leagues" /> },
              { path: 'account', element: <AccountPage /> },
              { path: '*', element: <NotFoundPage /> },
            ],
          },
        ],
      },
    ],
  },
];
