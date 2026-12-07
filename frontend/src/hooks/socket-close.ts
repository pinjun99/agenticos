// Close codes that won't fix themselves by reconnecting with the same socket
// params: clean/intentional shutdowns and auth/policy rejections. Reconnecting
// on these just hammers the server (and, in Firefox, trips its built-in
// failed-reconnect throttle which then blocks every subsequent attempt locally
// before it even reaches the server). A dropped connection (1006) or an
// internal server error (1011+) is worth retrying; an auth close (4001) or a
// normal close (1000) is not.
const NO_RETRY_CLOSE_CODES = new Set([1000, 1001, 1005, 1008, 4001, 4003, 4401, 4403, 4404]);

/** Whether a dropped socket will be opened again. Auth and clean closes will not. */
export function socketCloseWillReconnect(code: number): boolean {
  return !NO_RETRY_CLOSE_CODES.has(code);
}
