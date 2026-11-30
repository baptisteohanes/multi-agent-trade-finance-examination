import { StrictMode, useState } from "react";
import { createRoot } from "react-dom/client";
import { Api } from "./api";
import { App, SignedOut } from "./App";
import { MsalAuth, loadConfig, type AuthClient } from "./auth";
import "./styles/tokens.css";
import "./styles/base.css";
import "./styles/shell.css";
import "./styles/components.css";
import "./styles/pages.css";
import "./styles/responsive.css";

function Root({ auth }: { auth: AuthClient }) {
  const [api] = useState(() => new Api(auth));
  return auth.session() ? <App auth={auth} api={api} /> : <SignedOut onSignIn={() => void auth.signIn()} />;
}

async function start(): Promise<void> {
  const container = document.getElementById("root");
  if (!container) return;
  const root = createRoot(container);
  try {
    const auth = await MsalAuth.create(await loadConfig());
    root.render(<StrictMode><Root auth={auth} /></StrictMode>);
  } catch (error) {
    root.render(<p role="alert" className="error">The workbench could not start: {error instanceof Error ? error.message : "unknown error"}</p>);
  }
}

void start();
