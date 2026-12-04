# Redaction specs

Example client redaction specs for `entrove.redaction`. Every example value in them is synthetic.

- `agentic_cs.json`: a spec for the agentic CS agent (Runa gift card and payout support): order ids, shop references, payout links, gift card serials and PANs, PINs, Danish CPR and other national ids, bank details, error codes to keep, and name cues in English, Danish, German and French.
- `agentic_cs.md`: the same spec in Markdown, the authoring form.

## Using a spec

```python
from entrove.redaction import RedactionSpec, redact_activity, redact_text

spec = RedactionSpec.load("agentic_cs.json")  # compiled and self-tested once; raises RedactionSpecError
known = {"name": [ticket.requester_name], "email": [ticket.requester_email]}
clean = redact_activity(activity, spec=spec, known=known)
summary = redact_text(text, spec=spec, known=known).text
```

A spec's passes and known values are model-free and in-process. They run after the built-in rules, on the same normalised text; a spec's `keep` values are set aside before any rule runs.

- `known={"name": ["Jane Doe"], "id": ["E-01KY…"]}` on `redact_text` or `redact_activity` masks those values wherever they appear, ignoring case and accents (`JOSE` matches `José`, `Soren` matches `Søren`). A name also matches each of its parts and a possessive (`Jane`, `Doe`, `Jane's`, `Janes`); a name or part under four letters (`An`, `Do`) or that is also a common word (`Will`, `Rose`) only when capitalised. Keys (`intent`, workflow and step keys) are checked without known values, so a short name never refuses `do_not_contact`. Known values are never logged or put in an error.
- `spec=RedactionSpec.load("pii_shapes.json")` (or `.md`, or just the path, loaded once) adds the client's own formats. A shape is a format mask, `{"name": "order_id", "kind": "id", "mask": "[EO]-{X:26}", "examples": [...]}`, or a keyword window, `{"after": ["pin"], "within_words": 4, "value": "{9:3-8}", ...}`, with an optional checksum (`"validate"`: `luhn`, `mod97`, `mod11`, `dk_cpr`, `se_personnummer`, `pl_pesel`, `nl_bsn`). Masks are literals plus `{9:n}` digits, `{A:n}`/`{a:n}` capitals/lowercase, `{X:n}` capitals or digits, `{x:n}` letters or digits, `{[set]:min-max}`, `{U:1}` a UUID, `[EO]` one of a set, and `?` for an optional character; there is no raw regex, and every mask compiles to a pattern with bounded work. `keep` masks protect values no rule may mask, such as error codes, and `name_cues` (`"hi"`, `"regards"`, `"my name is"`, `"from:"`) mask the capitalised name after them as `[name]`, with any title before it kept and particles (`van der`) masked with it. `not_names` lists words that are a name only next to another name word, such as the company: "Thanks Runa" is kept, "Regards, Runa Hansen" is masked. A keep mask needs a literal character, and a keep match that overlaps a known value doesn't hold. Keyword windows have no stoplists of their own: "PIN for the return is 4821" is masked; say what isn't a value with a validator and `not` examples. `refuse_in_ids: true` makes `redact_activity` refuse an id that holds that shape.
- At load, every example must be masked and every `not` and `keep` example sent as written, or `RedactionSpecError` is raised, naming the shape and the example's number but never the example.

## Known limits

- Shapes with a `validate` run before the built-in rules (but never inside an email address, URL, checked card or IBAN, international phone number or known value), so their kind wins: a dashed CPR is `[id]`. They run again after the built-ins, for what the first pass had to leave. Shapes without one run after, so the built-ins name the kind when both match: a sort code or account number after the word "code" comes out `[code]`. Masked either way.
- A name that is neither a known value nor right after a cue is sent. Cues need the name capitalised. With a spec or known values, up to three capitalised words next to a `[name]` mask join it ("Kind regards, [name] Thompson" loses "Thompson"), except a word that only starts the sentence ("Yesterday [name] wrote").
- The built-in code window (not a spec's) still scans to the end of the sentence for each keyword, so text repeating a keyword thousands of times ("#pin #pin …") takes about a second per 40,000 characters. This predates specs.
