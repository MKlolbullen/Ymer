/**
 * Client for Flask's internal collab API (backend/ymer/internal.py). Flask stays the
 * single source of truth for who may open a document and owns the database schema;
 * this service only relays Yjs state to and from it.
 */

export type Authorization = {
  user: { id: string; display_name: string };
  role: "owner" | "editor" | "commenter" | "viewer";
  read_only: boolean;
};

/**
 * Raised when Flask refuses a connection: bad token, no access, not a document, or a
 * request it will not accept at all (malformed, too large).
 */
export class AccessDenied extends Error {
  readonly status: number;
  constructor(status: number) {
    super(status === 401 ? "unauthorized" : "forbidden");
    this.status = status;
  }
}

/** Raised when Flask no longer has the page a document belongs to, so it can never be saved. */
export class DocumentGone extends Error {}

/**
 * Raised when Flask refuses to store a document as it is (too large, malformed, the
 * service's secret not accepted). Sending the same bytes again gets the same answer.
 */
export class StoreRejected extends Error {
  readonly status: number;
  constructor(documentName: string, status: number) {
    super(`store ${documentName} was refused: ${status}`);
    this.status = status;
  }
}

/**
 * Whether an HTTP status says "not now" (Flask or something in front of it is failing,
 * slow or busy) and not "no". Any other status that is not a success is an answer about
 * the request itself. Taking those for an outage would let a client that makes Flask
 * reject its request (an oversized token is answered 413) pass as "could not be checked".
 */
function transient(status: number): boolean {
  return status >= 500 || status === 408 || status === 429;
}

/**
 * Longest token and document name passed on to Flask. Real tokens are a few hundred
 * characters and names a UUID with a short prefix. Both come from the client, before it
 * has proved anything, so anything longer is refused here.
 */
export const MAX_TOKEN_LENGTH = 4096;
export const MAX_NAME_LENGTH = 128;

const sleep = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));

// A request Flask never answers must fail, or the retry that follows it never starts.
const READ_TIMEOUT_MS = 10_000;
const STORE_TIMEOUT_MS = 30_000;

export class Backend {
  private readonly baseUrl: string;
  private readonly secret: string;
  private readonly retryDelays: readonly number[];

  /**
   * `retryDelays`: pauses before asking again when a read fails for a reason that may
   * pass (Flask restarting, a dropped connection). Short, because a client is waiting.
   */
  constructor(baseUrl: string, secret: string, retryDelays: readonly number[] = [200, 600]) {
    this.baseUrl = baseUrl;
    this.secret = secret;
    this.retryDelays = retryDelays;
  }

  private url(path: string): string {
    return `${this.baseUrl}/internal/collab${path}`;
  }

  private headers(extra: Record<string, string> = {}): Record<string, string> {
    return { "X-Ymer-Collab-Secret": this.secret, ...extra };
  }

  /** Run a read again after an outage-like failure. A refusal is an answer and is not retried. */
  private async retrying<T>(attempt: () => Promise<T>): Promise<T> {
    for (const delay of this.retryDelays) {
      try {
        return await attempt();
      } catch (error) {
        if (error instanceof AccessDenied) throw error;
        await sleep(delay);
      }
    }
    return attempt();
  }

  /**
   * Who a token belongs to and what they may do with a document. Throws AccessDenied
   * when Flask says no, and any other error when Flask could not be asked.
   * `retry: false` asks once: for checks that are repeated anyway.
   */
  async authorize(token: string, documentName: string, { retry = true } = {}): Promise<Authorization> {
    if (token.length > MAX_TOKEN_LENGTH || documentName.length > MAX_NAME_LENGTH) throw new AccessDenied(401);
    const attempt = async () => {
      const response = await fetch(this.url("/authorize"), {
        method: "POST",
        headers: this.headers({ "Content-Type": "application/json" }),
        body: JSON.stringify({ token, document: documentName }),
        signal: AbortSignal.timeout(READ_TIMEOUT_MS),
      });
      if (response.ok) return (await response.json()) as Authorization;
      if (transient(response.status)) throw new Error(`authorize failed: ${response.status}`);
      throw new AccessDenied(response.status);
    };
    return retry ? this.retrying(attempt) : attempt();
  }

  /**
   * Whether Flask and its database answer right now. Asks for a document that cannot
   * exist: "not found" means both work.
   */
  async answers(): Promise<boolean> {
    try {
      const response = await fetch(this.url("/documents/00000000-0000-0000-0000-000000000000"), {
        headers: this.headers(),
        signal: AbortSignal.timeout(READ_TIMEOUT_MS),
      });
      return response.status < 500;
    } catch {
      return false;
    }
  }

  /** The stored Yjs state, or null for a document nobody has written to yet. */
  fetchDocument(documentName: string): Promise<Uint8Array | null> {
    return this.retrying(async () => {
      const response = await fetch(this.url(`/documents/${encodeURIComponent(documentName)}`), {
        headers: this.headers(),
        signal: AbortSignal.timeout(READ_TIMEOUT_MS),
      });
      if (response.status === 204) return null;
      // Anything else must fail loudly: treating an outage as "empty" would let the next
      // save overwrite real content with a blank document.
      if (!response.ok) throw new Error(`fetch ${documentName} failed: ${response.status}`);
      return new Uint8Array(await response.arrayBuffer());
    });
  }

  /** One attempt; the server keeps a document that could not be saved and tries again. */
  async storeDocument(documentName: string, state: Uint8Array, userId?: string): Promise<void> {
    const response = await fetch(this.url(`/documents/${encodeURIComponent(documentName)}`), {
      method: "PUT",
      headers: this.headers({
        "Content-Type": "application/octet-stream",
        ...(userId ? { "X-Ymer-User-Id": userId } : {}),
      }),
      body: state as Uint8Array<ArrayBuffer>,
      signal: AbortSignal.timeout(STORE_TIMEOUT_MS),
    });
    if (response.ok) return;
    if (response.status === 404) throw new DocumentGone(`store ${documentName} failed: the page no longer exists`);
    if (transient(response.status)) throw new Error(`store ${documentName} failed: ${response.status}`);
    throw new StoreRejected(documentName, response.status);
  }
}
