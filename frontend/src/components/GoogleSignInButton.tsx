import { useState } from "react";
import { useAuth } from "../context/AuthContext";
import { extractError } from "../services/api";

interface GoogleSignInButtonProps {
  mode?: "sign-in" | "link";
  onSuccess?: () => void;
}

export default function GoogleSignInButton({ mode = "sign-in", onSuccess }: GoogleSignInButtonProps) {
  const { googleLogin, linkGoogle } = useAuth();
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  const continueWithGoogle = async () => {
    setError("");
    setLoading(true);
    try {
      const { getGoogleIdToken } = await import("../auth/firebase");
      const idToken = await getGoogleIdToken();
      if (mode === "link") {
        await linkGoogle(idToken);
      } else {
        await googleLogin(idToken);
      }
      onSuccess?.();
    } catch (err) {
      const code = typeof err === "object" && err !== null && "code" in err && typeof err.code === "string"
        ? err.code
        : "";
      if (code === "auth/popup-closed-by-user" || code === "auth/cancelled-popup-request") {
        return;
      }
      if (code === "auth/unauthorized-domain") {
        setError("This site is not authorized for Firebase sign-in. Add its domain in Firebase Authentication settings.");
      } else {
        setError(extractError(err));
      }
    } finally {
      setLoading(false);
    }
  };

  return (
    <div>
      <button
        type="button"
        onClick={continueWithGoogle}
        disabled={loading}
        className="w-full flex items-center justify-center gap-3 rounded-lg border border-bg-border bg-bg-2 px-4 py-2.5 text-sm font-medium text-text transition-colors hover:bg-bg-3 disabled:cursor-not-allowed disabled:opacity-50"
      >
        <svg aria-hidden="true" viewBox="0 0 48 48" className="h-5 w-5">
          <path fill="#4285F4" d="M43.6 24.5c0-1.4-.1-2.8-.4-4.1H24v7.8h11a9.4 9.4 0 0 1-4.1 6.2v5.1h6.6c3.9-3.6 6.1-8.8 6.1-15Z" />
          <path fill="#34A853" d="M24 44c5.5 0 10.1-1.8 13.5-4.8l-6.6-5.1c-1.8 1.2-4.1 2-6.9 2-5.3 0-9.8-3.6-11.4-8.4H5.8v5.3A20 20 0 0 0 24 44Z" />
          <path fill="#FBBC05" d="M12.6 27.7a12 12 0 0 1 0-7.4V15H5.8a20 20 0 0 0 0 18Z" />
          <path fill="#EA4335" d="M24 11.9c3 0 5.7 1 7.8 3.1l5.8-5.8C34.1 5.9 29.5 4 24 4A20 20 0 0 0 5.8 15l6.8 5.3c1.6-4.8 6.1-8.4 11.4-8.4Z" />
        </svg>
        {loading ? "Connecting…" : mode === "link" ? "Link Google account" : "Continue with Google"}
      </button>
      {error && <p role="alert" className="mt-3 rounded-lg bg-danger/10 px-3 py-2 text-sm text-danger">{error}</p>}
    </div>
  );
}
