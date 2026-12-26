import type { FirebaseOptions } from "firebase/app";
import type { UserCredential } from "firebase/auth";
import { api } from "./common";

export type Config = {
  firebase: FirebaseOptions | null;
  googleAuth: boolean;
  emailAuth: boolean;
  adminKeyLogin: boolean;
  pauseSignups: boolean;
  notice: string;
  freeProjectLimit: number;
  landingUrl: string;
};

let configuration: Promise<Config> | undefined;
export function config(refresh = false): Promise<Config> {
  if (refresh) configuration = undefined;
  return (configuration ??= api("config").catch((error) => {
    configuration = undefined;
    throw error;
  }));
}

const pending = "vault-google-redirect";
async function initialize() {
  const [{ firebase }, app, sdk] = await Promise.all([
    config(),
    import("firebase/app"),
    import("firebase/auth"),
  ]);
  if (!firebase) throw new Error("Sign-in is unavailable.");
  const auth = sdk.initializeAuth(app.initializeApp(firebase), {
    persistence: sdk.browserSessionPersistence,
    popupRedirectResolver: sdk.browserPopupRedirectResolver,
  });
  return { auth, sdk };
}
let instance: ReturnType<typeof initialize> | undefined;
function client() {
  return (instance ??= initialize().catch((error) => {
    instance = undefined;
    throw error;
  }));
}

// Vault uses its own HttpOnly session once this short-lived credential is exchanged.
async function token(
  credential: UserCredential,
  name?: string,
  onVerification?: (sent: boolean) => void,
) {
  const { auth, sdk } = await client();
  try {
    if (name)
      await sdk.updateProfile(credential.user, { displayName: name.trim() });
    if (onVerification && !credential.user.emailVerified) {
      try {
        await sdk.sendEmailVerification(credential.user);
        onVerification(true);
      } catch {
        // Email delivery is optional and must never block a valid login.
        onVerification(false);
      }
    }
    return await credential.user.getIdToken(!!name);
  } finally {
    await sdk.signOut(auth);
  }
}

export async function signInWithGoogle() {
  const { auth, sdk } = await client();
  const provider = new sdk.GoogleAuthProvider();
  try {
    return await token(await sdk.signInWithPopup(auth, provider));
  } catch (error) {
    if ((error as { code?: string }).code !== "auth/popup-blocked") throw error;
    sessionStorage.setItem(pending, "1");
    try {
      return await sdk.signInWithRedirect(auth, provider);
    } catch (redirectError) {
      sessionStorage.removeItem(pending);
      throw redirectError;
    }
  }
}

export async function redirectToken() {
  if (!sessionStorage.getItem(pending)) return;
  sessionStorage.removeItem(pending);
  const { auth, sdk } = await client();
  const result = await sdk.getRedirectResult(auth);
  if (!result)
    throw new Error(
      "Google sign-in didn't finish. Allow pop-ups or sign in with email.",
    );
  return token(result);
}

export async function signInWithEmail(
  email: string,
  password: string,
  onVerification?: (sent: boolean) => void,
) {
  const { auth, sdk } = await client();
  return token(
    await sdk.signInWithEmailAndPassword(auth, email.trim(), password),
    undefined,
    onVerification,
  );
}

export async function signUpWithEmail(
  email: string,
  password: string,
  name: string,
  onVerification?: (sent: boolean) => void,
) {
  const { auth, sdk } = await client();
  return token(
    await sdk.createUserWithEmailAndPassword(auth, email.trim(), password),
    name,
    onVerification,
  );
}
