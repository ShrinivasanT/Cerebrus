/** Split-screen frame for the sign-in, signup and pending pages. */
import type { ReactNode } from "react";

import { Icon } from "./Icon";

export function AuthLayout({ children }: { children: ReactNode }) {
  return (
    <div className="auth">
      <aside className="auth-art" aria-hidden="true">
        <div className="brand">
          <span className="brand-mark">
            <Icon name="brain" size={18} />
          </span>
          Company Brain
        </div>
        <div>
          <h2>Your company's knowledge, one message away.</h2>
          <p>
            Ask in Telegram and get answers from the documents you are allowed to open, with sources. Connect your
            own Drive, mail and calendar for answers about your work.
          </p>
          <ul>
            <li>
              <Icon name="lock" size={16} /> Every answer respects Drive sharing and admin policies
            </li>
            <li>
              <Icon name="check" size={16} /> Actions like sending mail always ask you first
            </li>
            <li>
              <Icon name="chart" size={16} /> See your own usage and every step of each answer
            </li>
          </ul>
        </div>
        <div className="fine">Private to your organisation.</div>
      </aside>
      <main className="auth-panel">
        <div className="auth-card">{children}</div>
      </main>
    </div>
  );
}
