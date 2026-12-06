import type { Metadata } from 'next';
import './theme.css';
import './globals.css';

export const metadata: Metadata = { title: '{{app}}' };

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>
        <header className="app-header">
          <div className="container">
            <a className="brand" href="/">
              {{app}}
            </a>
          </div>
        </header>
        <main className="app-main container container-narrow">{children}</main>
      </body>
    </html>
  );
}
