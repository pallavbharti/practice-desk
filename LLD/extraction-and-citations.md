# Extraction and citations

## Steps

1. **Check:** type from bytes, size, page count, can it be opened.
2. **Classify each page:** text layer → digital; under 20 characters with graphics, or a broken text layer → OCR; text plus large images → mixed; otherwise blank.
3. **Segments:** text runs with boxes from pdfplumber or RapidOCR. Nothing else creates coordinates. Sideways pages are rotated upright first, and boxes refer to that upright image.
4. **Layout:** remove tilt for grouping only, form lines, then tables (a header of three or more cells plus aligned rows, wrapped cells joined), then two-column boxes read column by column.
5. **Review flags** (below).
6. **Fields:** found by labels and header words, never by vendor template.
7. **Arithmetic:** quantity x price per row, rows vs subtotal, rows − discount + tax + charges ± rounding vs total. Tolerance 0.05. Printed values are never changed.

## Review flags

| Flag | Trigger |
|---|---|
| `handwriting` | Stroke colour clearly more saturated than the page's printed text, or a handwriting font |
| `pen_overlap` | Coloured pen strokes cross a printed line |
| `low_confidence` | OCR score below 0.90 |
| `not_a_number` | No digit under a quantity, price, tax or amount header |
| `ILLEGIBLE_REGION` | Coloured strokes that no text box explains, such as a scribble |

Confidence alone is not enough: OCR read a handwritten "47" as "th" with a score of 1.00. The number-column and ink checks caught it.

## Party roles

A name gets its role from the heading of the box it sits in. A GSTIN belongs to a party only if printed in the same box. Documents are linked only by an exact normalised legal or trade name. "Lockstep Footwear Works" is a manufacturer on an invoice with no GSTIN anywhere, so the answer is "not found", not the seller's GSTIN.

Goods are matched by line-item description and HSN chapter, which is why "steel-toe boots" (chapter 64) do not count as steel (72, 73).

## From answer to pixel

| Level | Stored |
|---|---|
| Segment | Text, box, confidence, review flag |
| Passage | Its lines, each with page and box |
| Citation | Exact quote → the lines it covers → their boxes |
| Link | Client, document, page, boxes; the viewer draws them over the page image |

A passage is one numbered clause, one table row (with its headers) or one boxed block. Clauses over 230 words split only at sentence ends.

## Choosing and refusing

- Candidates: BM25 over Postgres text vectors and cosine similarity, merged by reciprocal rank. At most two results per section.
- If a clause names another section ("overrides ... Section 01"), that section is loaded too.
- The sentence must contain the kind of fact asked for: a duration for "how long", an amount for "how much".
- Minimum similarity is 0.45 with such a fact, or 0.60 without one unless 60% of the question's own words are present. Otherwise: "Not found in the indexed documents", with the closest passages labelled as unconfirmed.
- Other clauses with a different value appear separately, with the reason if the text states which one governs.

## Evidence cache

| | |
|---|---|
| Stores | Ranked passages and facts, not the final wording |
| Key | SHA-256 of firm, client, document filter, normalised question, client index version, embedding model, search version |
| Limits | 500 entries, 50 per client, 15 minutes, least recently used first |
| Invalidation | Ready and delete raise the index version in the same transaction; a changed filter or model changes the key |
| Race | Version and evidence are read in one repeatable-read snapshot |
| Visible as | `retrieval.cache`, `computedAt`, `evidenceMs` |
