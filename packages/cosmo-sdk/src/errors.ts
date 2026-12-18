/** An error the Cosmo backend returned; `message` is written for people and is safe to show. */
export class CosmoApiError extends Error {
  override readonly name = "CosmoApiError";
  constructor(
    message: string,
    readonly status: number,
    /** the Microsoft session behind the token has ended: sign in again */
    readonly sessionExpired = false,
    readonly body: unknown = undefined,
  ) {
    super(message);
  }

  /** worth retrying with the same request (network trouble or the server briefly unavailable) */
  get transient(): boolean {
    return this.status === 0 || this.status === 502 || this.status === 503 || this.status === 504;
  }
}

/** Sign-in could not be completed (bad state, expired code, Microsoft refused). */
export class CosmoAuthError extends Error {
  override readonly name = "CosmoAuthError";
}
