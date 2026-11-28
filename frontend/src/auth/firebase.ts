import { getApps, initializeApp } from "@firebase/app";
import {
  getAuth,
  GoogleAuthProvider,
  inMemoryPersistence,
  setPersistence,
  signInWithPopup,
} from "@firebase/auth";

const requiredFirebaseConfig = {
  apiKey: import.meta.env.VITE_FIREBASE_API_KEY,
  authDomain: import.meta.env.VITE_FIREBASE_AUTH_DOMAIN,
  projectId: import.meta.env.VITE_FIREBASE_PROJECT_ID,
  storageBucket: import.meta.env.VITE_FIREBASE_STORAGE_BUCKET,
  messagingSenderId: import.meta.env.VITE_FIREBASE_MESSAGING_SENDER_ID,
  appId: import.meta.env.VITE_FIREBASE_APP_ID,
};

export function getFirebaseAuth() {
  if (Object.values(requiredFirebaseConfig).some(value => !value)) {
    throw new Error("Google sign-in is not configured. Set the VITE_FIREBASE_* frontend environment values.");
  }
  const app = getApps()[0] || initializeApp(requiredFirebaseConfig);
  return getAuth(app);
}

export async function getGoogleIdToken() {
  const auth = getFirebaseAuth();
  await setPersistence(auth, inMemoryPersistence);
  const result = await signInWithPopup(auth, new GoogleAuthProvider());
  return result.user.getIdToken();
}

export async function signOutFirebaseIfInitialized() {
  const app = getApps()[0];
  if (app) {
    await getAuth(app).signOut();
  }
}
