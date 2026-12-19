# GST HSN Master — provenance

- Source file: `HSN_SAC.xlsx` (user-confirmed download from the official GST Portal, GSTR-1 Table 12 HSN list)
- Source SHA-256: `051108e31063f1ef0d6dfb005a622bcc848878fa2d94fae51a73e67f8916871e` (matches the hash provided by the user; verified 2026-12-15)
- Sheet converted: `HSN_MSTR` only (`HSN_CD`, `HSN_Description`). `SAC_MSTR` was **excluded entirely** — no SAC codes are in the installed master.
- Installed file: `backend/app/data/gst_hsn_master.json` — 2,281,240 bytes, SHA-256 `0f115d7fa15fc70454eacf5fe56f7930a7a8bffd826b7a28f9fd832175b7ffd7`
- Conversion: `python tools/hsn_master_convert.py --sheet HSN_MSTR --skip-code "2307 00" --skip-code "2514 00" <source> <dest>` (2026-12-15)

## Counts from the source sheet (HSN_MSTR)

- Data rows (excluding header): 21,935
- Installed codes: **21,933** unique codes, 0 duplicates, 0 conflicting descriptions, 0 blank codes, 0 blank descriptions, 0 remaining parse errors
- Codes preserved verbatim as text, including leading zeros (e.g. `01`, `0101`); no digits were invented, shortened, or normalized in installed rows.

## Explicitly excluded rows (not silently discarded)

Owner decision 2026-12-15 (collision detected before installation):

| Row | Source code (verbatim) | Source description | Reason excluded |
|---|---|---|---|
| 3193 | `2307 00` | RESIDUES AND WASTE FROM THE FOOD INDUSTRIES; PREPARED ANIMAL FODDER~Wine lees; argol | Whitespace-grouped code; removing the space gives `230700`, which already exists as row 3194 (“WINE LEES, ARGOL”) with a different description — collision, so this row was excluded rather than deduplicated/normalized. |
| 3394 | `2514 00` | SALT; SULPHUR; EARTHS AND STONE; PLASTERING MATERIALS, LIME AND CEMENT~Slate, whether or not roughly trimmed or merely cut, by sawing or otherwise,_x000D_\ninto blocks or slabs of a rectangular (including square) shape | Whitespace-grouped code; removing the space gives `251400`, which already exists as row 3395 (“SLATE, WHETHER OR NOT ROUGHLY TRIMMED OR MERELY CUT, BY SAWING OR OTHERWISE, INTO BLOCKS OR SLABS OF A RECTANGULAR (INCLUDING SQUARE) SHAPE”) with a different description — collision, excluded. |

No normalization was applied to any installed code. The spaced forms above are therefore **not** in the installed master; `230700`/`251400` in the master are the pre-existing digit-only rows (3194/3395) with their own descriptions.

## Verification spot-checks

- `1702` exists with exact description: “OTHER SUGARS, INCLUDING CHEMICALLY PURE LACTOSE, MALTOSE, GLUCOSE AND FRUCTOSE, IN SOLID FORM; SUGAR SYRUPS NOT CONTAINING ADDED FLAVOURING OR COLOURING MATTER; ARTIFICIAL HONEY, WHETHER OR NOT MIXED WITH NATURAL HONEY; CARAMEL”
- SAC example `995411` absent; spaced codes absent; leading-zero code `01` present (“LIVE ANIMALS”).

## Scope

This master validates HSN **code membership and descriptions** for Table 12 reporting and draft corrections. It does **not** determine the correct HSN classification or GST rate for any product — that remains the taxpayer's determination from the goods/services themselves.
