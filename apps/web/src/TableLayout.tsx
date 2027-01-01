import { Outlet } from 'react-router';
import { Footer } from './Footer';
import './games/table/table.css';

/**
 * Layout for the live table (S-6.4.1): no header or navigation, so the seats get the window. The
 * footer stays, so the legal notice is on every page (S-1.6.6).
 */
export function TableLayout() {
  return (
    <div className="shell shell-table">
      <main id="main" tabIndex={-1} className="shell-main">
        <Outlet />
      </main>
      <Footer />
    </div>
  );
}
