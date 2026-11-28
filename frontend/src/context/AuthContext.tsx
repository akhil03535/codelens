import React, { createContext, useCallback, useContext, useEffect, useState } from "react";
import { authApi, setAccessToken } from "../services/api";

interface User {
  id: string;
  email: string;
  username: string;
  full_name?: string;
  profile_picture?: string | null;
  auth_provider?: string;
}

interface AuthState {
  user: User | null;
  token: string | null;
  loading: boolean;
}

interface AuthContextType extends AuthState {
  login: (email: string, password: string) => Promise<void>;
  signup: (email: string, username: string, password: string, fullName?: string) => Promise<void>;
  googleLogin: (idToken: string) => Promise<void>;
  linkGoogle: (idToken: string) => Promise<void>;
  logout: () => Promise<void>;
}

const AuthContext = createContext<AuthContextType | null>(null);

function persistSession(data: { access_token: string; user: User }, setState: React.Dispatch<React.SetStateAction<AuthState>>) {
  setAccessToken(data.access_token);
  setState({ user: data.user, token: data.access_token, loading: false });
}

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [state, setState] = useState<AuthState>({ user: null, token: null, loading: true });

  useEffect(() => {
    localStorage.removeItem("cl_token");
    localStorage.removeItem("cl_user");
    let active = true;
    const restoreSession = () => {
      void authApi.refresh().then(data => {
        if (active) persistSession(data, setState);
      }).catch(() => {
        if (active) {
          setAccessToken(null);
          setState({ user: null, token: null, loading: false });
        }
      });
    };
    const handleExpiredSession = () => {
      setAccessToken(null);
      setState({ user: null, token: null, loading: false });
    };

    window.addEventListener("auth:expired", handleExpiredSession);
    restoreSession();
    return () => {
      active = false;
      window.removeEventListener("auth:expired", handleExpiredSession);
    };
  }, []);

  const login = useCallback(async (email: string, password: string) => {
    const data = await authApi.login(email, password);
    persistSession(data, setState);
  }, []);

  const signup = useCallback(async (email: string, username: string, password: string, fullName?: string) => {
    const data = await authApi.signup(email, username, password, fullName);
    persistSession(data, setState);
  }, []);

  const googleLogin = useCallback(async (idToken: string) => {
    const data = await authApi.google(idToken);
    persistSession(data, setState);
  }, []);

  const linkGoogle = useCallback(async (idToken: string) => {
    const user = await authApi.linkGoogle(idToken);
    setState(current => ({ ...current, user }));
  }, []);

  const logout = useCallback(async () => {
    try {
      await authApi.logout();
    } finally {
      setAccessToken(null);
      setState({ user: null, token: null, loading: false });
      const { signOutFirebaseIfInitialized } = await import("../auth/firebase");
      await signOutFirebaseIfInitialized();
    }
  }, []);

  return (
    <AuthContext.Provider value={{ ...state, login, signup, googleLogin, linkGoogle, logout }}>
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth() {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be used within AuthProvider");
  return ctx;
}
