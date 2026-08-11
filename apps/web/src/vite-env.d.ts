/// <reference types="vite/client" />

interface ImportMetaEnv {
  /** API origin in production. Unset locally, where the Vite proxy handles /api. */
  readonly VITE_API_URL?: string;
}
