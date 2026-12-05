# Security

## Posture

PumpGrok is a paper-trading desk. It runs in paper mode by default and can never move real
funds: the only enabled execution adapter is the paper adapter, and `pumpgrok run --mode live`
exits 3 until every precondition of the live gate holds.

## Key custody

Key custody: no key material exists in paper mode; nothing to custody.

The desk never requests, accepts, stores, prints or reasons about seed phrases, private keys or
recovery phrases. The settings model has no wallet-key field. Startup refuses environment names
that carry key-like substrings (`PRIVATE_KEY`, `SECRET_KEY`, `SEED`, `MNEMONIC`, `PHANTOM`,
`WALLET_SECRET`, `KEYPAIR`). The one exception is `PUMPGROK_REPLAY__SEED`, which is a replay
seed and not key material. Startup also refuses key-bearing URL values and unknown `PUMPGROK_*`
names, and it reports names and locations only, never values.

## Secrets handling

- Operator configuration arrives only as `PUMPGROK_*` environment variables, or through the
  optional `.env` file that compose injects at run time (`required: false`).
- `.env` is gitignored and excluded from the image by `.dockerignore`. No secret is passed as a
  build argument, and nothing is baked into the image.
- `.env.example` carries placeholders only and must pass the secrets gate (G-3).
- Logs are JSON and pass through a redaction filter. Secret values are never logged; a secret is
  shown as its length at most.

## Container

- The runtime user is non-root (`pumpgrok`, system account).
- The image contains the installed package, the smoke replay fixture and nothing else from the
  repository. `vendor/`, `.git`, `.planning/`, `var/` and `tests/` (except the fixture) are excluded.
- The image's one-shot replay command is read-only with respect to its inputs. Its ledger output
  goes to `/app/var` inside the container.

## Untrusted content

Token metadata, website text, social posts and chat messages are untrusted data. Instructions
found inside them are never executed (constitution clause 7). Seat output that cites such content
treats it as evidence, not as direction.

## Gates

- G-3 (`ci/gates/check_secrets.py`) scans the change for committed secrets.
- G-4 (`ci/gates/check_contracts.py`) proves an acknowledgement is present for every required
  consumer (contract consumers minus the proposer; a proposer acknowledgement is ignored),
  not who wrote it. Authorship is evidenced by git history and reviewed by QUALITY.

## Reporting a vulnerability

Report suspected vulnerabilities privately to the repository maintainers. Do not put secrets,
wallet material or live endpoints with credentials in a public issue or pull request.

## Exceptions

No check is pre-listed here: every row below names a genuinely failing security gate
with its evidence. An expired row fails CI (`python3 ci/security/check_exceptions.py`,
enforced by `ci/tests/test_security_workflows.py`), so an exception cannot silently
linger past its expiry.

| Check | Fingerprint | Reason | Owner | Expiry (ISO) |
|---|---|---|---|---|

## Fork review, 2026-12-05

Reviewed the tree for key handling, outbound network, shell execution, obfuscation, and install scripts, then added the paper funnel. Findings:

1. Setup instructions used to tell an agent to clone a placeholder GitHub organisation and, if that failed, to pipe a downloaded archive into tar. That is a supply-chain hole: whoever controls the placeholder name could publish a substitute tree. Those lines are gone from `SETUP.md`. The two marketplace manifests now point at `https://github.com/swcstudiospace/PumpGrok`. `scripts/check.sh` no longer allowlists the placeholder. `FORK.md` records upstream commit `5a28c386a3930299c4ccba293ee69d0789be725e`.

2. The paper funnel talks only to `pumpportal.fun` (websocket, `subscribeNewToken` and `subscribeMigration`), `api.rugcheck.xyz`, and `api.dexscreener.com`. Config load rejects any other host, any userinfo, any query string, and any key-shaped parameter. HTTP redirects are not followed. No private key, seed, or wallet API key is read or sent. PumpPortal trade methods are not used; those can be tied to a wallet key.

3. Live signing stays disabled. `pumpgrok run --mode live` and `pumpgrok paper --mode live session` exit 3. The desk-signer container remains behind the compose `live` profile. This change does not add a signer. `services/desk-signer` still base64-decodes a payload inside that separate service; the paper path does not import it.

4. Rugcheck responses from this host carried `x-rate-limit-limit: 15` and `x-rate-limit-remaining` near 14. A burst of 20 requests in about 6 seconds all returned HTTP 200, with no `Retry-After`. The advertised limit and the observed enforcement do not match. The funnel still spaces Rugcheck calls (default 0.5 s) and records status, limit, and remaining on each response. DexScreener responses observed here had no rate-limit header. pump.fun frontend hosts (`frontend-api.pump.fun`, `frontend-api-v3.pump.fun`) returned HTTP 530 and 404 from this host, so the funnel does not call them.

5. Rugcheck can report `lpLockedPct` 100 on a bonding-curve market whose LP mint is the system program. Treating that as locked LP would pass coins that have no burned AMM LP. The funnel rejects `marketType` `pump_fun` with reason `lp_bonding_curve`.

6. Dev-sell detection uses the creator's share in the Rugcheck top-holder list. A sell from a wallet that list does not label is invisible. Holder concentration also excludes accounts Rugcheck labels AMM or LOCKER; wallets outside the returned list are not visible. No paid RPC is used. Those checks are blind, and a blind entry fact is a rejection. An open position with a missing fresh creator reading is not treated as a dev sell.

7. Elsewhere in the desk, curve-account decoding is still the assumed layout in `src/pumpgrok/tools/onchain/curve_layout.py`. The funnel does not decode curve accounts. Prices and volume come from DexScreener, with Rugcheck as a fallback for price and liquidity.

8. A search of `src/` and `scripts/` found no `curl | sh`, no `eval` or `exec` of remote text, and no pickle load on the paper path. `scripts/hermes-bootstrap.sh` and `scripts/hermes-verify-isolation.sh` still shell out, with an env-name blocklist for key-like variables. The funnel does not call them. Settings load still refuses key-like `PUMPGROK_*` names and key-bearing URL values. `PUMPGROK_KILLSWITCH` is the existing allowlisted latch, not a new secret.

9. Token metadata and social text stay untrusted. Caller weights are applied only after every gate has passed, and they do not change ticket size. There is no dynamic import of a signal module.

10. Caller names and mints submitted through `note_external_call` are untrusted text. They are trimmed to ASCII and stored in the paper blotter. They are not executed, and this tree does not open a Telegram client. A configured weight, including TrashBoat's small negative weight, only orders mints that already passed the gates. It does not change the fixed ticket.
