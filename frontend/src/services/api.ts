import axios, { AxiosError, AxiosInstance, InternalAxiosRequestConfig } from "axios";

const API_PREFIX = "/api/v1";
const configuredApiBaseUrl = import.meta.env.VITE_API_BASE_URL?.trim().replace(/\/+$/, "");
const apiBaseUrl = configuredApiBaseUrl
  ? `${configuredApiBaseUrl.replace(/(?:\/api\/v1)+$/i, "")}${API_PREFIX}`
  : API_PREFIX;
let accessToken: string | null = null;
interface AuthSessionResponse {
  access_token: string;
  user: {
    id: string;
    email: string;
    username: string;
    full_name?: string;
    profile_picture?: string | null;
    auth_provider?: string;
  };
}
let refreshRequest: Promise<AuthSessionResponse> | null = null;

export const setAccessToken = (token: string | null) => {
  accessToken = token;
};

const http: AxiosInstance = axios.create({
  baseURL: apiBaseUrl,
  timeout: 300_000,
  withCredentials: true,
});

http.interceptors.request.use(cfg => {
  if (accessToken) cfg.headers.Authorization = `Bearer ${accessToken}`;
  return cfg;
});

type RetriableRequestConfig = InternalAxiosRequestConfig & { _authRetry?: boolean };

const refreshSession = () => {
  if (!refreshRequest) {
    refreshRequest = http.post<AuthSessionResponse>("/auth/refresh", {}).then(({ data }) => {
      setAccessToken(data.access_token);
      return data;
    }).finally(() => {
      refreshRequest = null;
    });
  }
  return refreshRequest;
};

http.interceptors.response.use(
  response => response,
  async (error: AxiosError) => {
    const request = error.config as RetriableRequestConfig | undefined;
    const endpoint = request?.url || "";
    const isGoogleLink = /\/auth\/google\/link(?:\?|$)/.test(endpoint);
    const isAuthEndpoint = !isGoogleLink && /\/auth\/(login|signup|google|refresh|logout)(?:\/|\?|$)/.test(endpoint);
    if (error.response?.status !== 401 || !request || request._authRetry || isAuthEndpoint) {
      return Promise.reject(error);
    }

    request._authRetry = true;
    try {
      const session = await refreshSession();
      request.headers.Authorization = `Bearer ${session.access_token}`;
      return http(request);
    } catch (refreshError) {
      setAccessToken(null);
      window.dispatchEvent(new Event("auth:expired"));
      return Promise.reject(refreshError);
    }
  }
);

const extractError = (err: unknown): string => {
  if (axios.isAxiosError(err)) {
    return err.response?.data?.detail || err.response?.data?.message || err.message || "Network error";
  }
  if (err instanceof Error) {
    return err.message;
  }
  return String(err || "Unknown error");
};

// ─── Auth ────────────────────────────────────────────────────────────────────
export const authApi = {
  login: async (email: string, password: string) => {
    const { data } = await http.post("/auth/login", { email, password });
    return data;
  },
  signup: async (email: string, username: string, password: string, full_name?: string) => {
    const { data } = await http.post("/auth/signup", { email, username, password, full_name });
    return data;
  },
  google: async (id_token: string) => {
    const { data } = await http.post("/auth/google", { id_token });
    return data;
  },
  linkGoogle: async (id_token: string) => {
    const { data } = await http.post("/auth/google/link", { id_token });
    return data;
  },
  refresh: async () => {
    return refreshSession();
  },
  logout: async () => {
    await http.post("/auth/logout", {});
  },
  me: async () => {
    const { data } = await http.get("/auth/me");
    return data;
  },
};

// ─── Repositories ─────────────────────────────────────────────────────────────
export const repoApi = {
  uploadGithub: async (github_url: string, description?: string) => {
    const { data } = await http.post("/repositories/github", { github_url, description });
    return data;
  },
  uploadZip: async (file: File) => {
    const form = new FormData();
    form.append("file", file);
    const { data } = await http.post("/repositories/zip", form, {
      headers: { "Content-Type": "multipart/form-data" },
    });
    return data;
  },
  list: async () => {
    const { data } = await http.get("/repositories");
    return data;
  },
  get: async (id: string) => {
    const { data } = await http.get(`/repositories/${id}`);
    return data;
  },
  status: async (id: string) => {
    const { data } = await http.get(`/repositories/${id}/status`);
    return data;
  },
  delete: async (id: string) => {
    await http.delete(`/repositories/${id}`);
  },
};

// ─── Chat ─────────────────────────────────────────────────────────────────────
export const chatApi = {
  createChat: async (repository_id: string, title?: string) => {
    const { data } = await http.post(`/chat/${repository_id}/chats`, { repository_id, title });
    return data;
  },
  listChats: async (repository_id: string) => {
    const { data } = await http.get(`/chat/${repository_id}/chats`);
    return data;
  },
  getMessages: async (repository_id: string, chat_id: string) => {
    const { data } = await http.get(`/chat/${repository_id}/chats/${chat_id}/messages`);
    return data;
  },
  sendMessage: async (repository_id: string, message: string, chat_id?: string) => {
    const { data } = await http.post(`/chat/${repository_id}/message`, { message, chat_id });
    return data;
  },
};

// ─── Analysis ─────────────────────────────────────────────────────────────────
export const analysisApi = {
  architecture: async (repository_id: string) => {
    const { data } = await http.post("/analyze/architecture", { repository_id });
    return data;
  },
  traceFlow: async (repository_id: string, feature: string) => {
    const { data } = await http.post("/analyze/flow", { repository_id, feature });
    return data;
  },
  investigateBug: async (repository_id: string, stack_trace: string, additional_context?: string) => {
    const { data } = await http.post("/analyze/bug", { repository_id, stack_trace, additional_context });
    return data;
  },
  documentation: async (repository_id: string) => {
    const { data } = await http.post("/analyze/documentation", { repository_id });
    return data;
  },
  onboarding: async (repository_id: string) => {
    const { data } = await http.post("/analyze/onboarding", { repository_id });
    return data;
  },
  dependencyGraph: async (repository_id: string) => {
    const { data } = await http.get(`/analyze/graph/${repository_id}`);
    return data;
  },
  search: async (repository_id: string, query: string, top_k = 10) => {
    const { data } = await http.post("/analyze/search", { repository_id, query, top_k });
    return data;
  },
};

export { extractError };
