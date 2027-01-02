# Publishers' catalogs — format, schema 1

How a publisher's character cards are listed for others: a **catalog** of all their cards, shared by
BitTorrent, kept current through a signed pointer in BitTorrent's DHT, and announced on Nostr by one
note per publisher. This is the part of card sharing that other people's computers read, and that can't
be changed once it's out; everything else (the app's database, its pages) can change from one version of
the app to the next. It replaces the per-card announcements of
[card-announcements.md](card-announcements.md); the card files, and their torrents, are made as that
document says.

**Status: draft** — schema 1, as of 31 December 2026. It may still change until the version of the app
that uses it is released; it is then fixed, and can only be extended, as [Changes](#changes) says.

It builds on:

- BitTorrent: [BEP 52](https://www.bittorrent.org/beps/bep_0052.html) (v2, and hybrid torrents),
  [BEP 47](https://www.bittorrent.org/beps/bep_0047.html) (padding files),
  [BEP 9](https://www.bittorrent.org/beps/bep_0009.html) (a torrent's description from peers),
  [BEP 44](https://www.bittorrent.org/beps/bep_0044.html) (signed items in the DHT),
  [BEP 46](https://www.bittorrent.org/beps/bep_0046.html) (a torrent that changes, and its link);
- Nostr: [NIP-01](https://github.com/nostr-protocol/nips/blob/master/01.md) (events, and addressable
  ones), [NIP-19](https://github.com/nostr-protocol/nips/blob/master/19.md) (npub),
  [NIP-31](https://github.com/nostr-protocol/nips/blob/master/31.md) (`alt`),
  [NIP-32](https://github.com/nostr-protocol/nips/blob/master/32.md) (languages),
  [NIP-36](https://github.com/nostr-protocol/nips/blob/master/36.md) (content warnings);
- keys and signatures: [BIP-340](https://github.com/bitcoin/bips/blob/master/bip-0340.mediawiki)
  (Nostr's Schnorr signatures), [RFC 8032](https://www.rfc-editor.org/rfc/rfc8032) (Ed25519),
  [RFC 5869](https://www.rfc-editor.org/rfc/rfc5869) (HKDF).

The words MUST, SHOULD and MAY have their usual meaning (RFC 2119).


## In short

- A publisher is identified by their **Nostr key**, as before. From its secret they derive a
  **catalog key** (Ed25519), which signs their catalogs and their DHT pointer. Their Nostr key signs
  the catalog key once: the **link**, which says the catalog key is theirs.
- A **catalog** is a torrent named `catalog`, hybrid (BitTorrent v1 and v2): `catalog.json` (the
  publisher and their cards), `catalog.sig` (its signature and the link), and a small WebP picture per
  card, `pictures/<sha256>.webp`. Card files are never in it: each card keeps its own torrent.
- A catalog lists the **latest version** of each card the publisher shares. A card left out is
  withdrawn. Each catalog has a **seq**: when it was made, in Unix seconds, always more than the last.
- The **DHT pointer** is a BEP 44 item under the catalog key, with the salt `reality-later-catalog`:
  the latest catalog's infohash and seq. Followers read it to find new versions.
- The **note** is one Nostr event per publisher (kind 32003, addressable: relays keep only the newest):
  where their catalog is, and what's in it (counts, languages, tags), to browse publishers before
  following one. Apps find the notes by the tag `t` = `ai-roleplay-card-catalog`.
- The **link** is BEP 46's magnet link (the catalog key and the salt), with the publisher's npub and
  the latest infohash: what a publisher gives out to be followed.


## An example

The example catalog of [the test vectors](#test-vectors) (its key is a public test key). Its
`catalog.json`, written here on several lines (the publisher writes it compactly: 1,472 bytes):

```json
{
  "format": "ai-roleplay-card-catalog",
  "schema": 1,
  "catalog_key": "5113239f32cf987712176a2a173d812752556eda531799c8d0eb5f9c024d6170",
  "publisher": {
    "key": "d26a1ef2eb3e3e72c32641593d2d0d335c008a09ddded309b481d1ff0a3f42f6",
    "name": "Marie",
    "about": "Cards I write, mostly slice of life."
  },
  "seq": 1767225600,
  "cards": [
    {
      "uuid": "550e8400-e29b-41d4-a716-446655440000",
      "title": "Reika Shichijo",
      "published_name": "Marie",
      "published_at": 1767225600,
      "rating": "sfw",
      "spec": "chara_card_v2",
      "file": {
        "sha256": "3efa2138076c56aafa32042fb5b36c789f956645e643783ebe66a5a3b0b2e0e6",
        "size": 1326,
        "extension": "png"
      },
      "infohash": "ce8146057fbe15141ebc751c78d2e972568c6bac",
      "description": "A university student and martial artist.\n\nReika trains every morning before class. Calm, precise, and a little too competitive: « Encore une fois ? » 🥋",
      "tags": ["anime", "university", "roleplay"],
      "language": "en",
      "trackers": ["udp://tracker.opentrackr.org:1337/announce"],
      "picture": "ae4f2d6580c79161161c2ec78be9976ce412f44663fa04baa5fb99242dad899d"
    },
    {
      "uuid": "0b9e1c3a-6f2d-4e8b-9a71-2c5d8e4f6a10",
      "title": "Hana",
      "published_name": "Marie",
      "published_at": 1767139200,
      "rating": "nsfw",
      "spec": "chara_card_v2",
      "file": {
        "sha256": "52134f52c3acc242906a24976f7283056e3035b4030c41ba6dea4309ab6cd69b",
        "size": 165,
        "extension": "json"
      },
      "infohash": "b3f1714ae84df3cfec6a90397fd7b4df563fe7f2",
      "description": "Une fleuriste dans une ville portuaire.\n\nElle connaît le langage des fleurs.",
      "tags": ["romance", "slice-of-life"],
      "language": "fr"
    }
  ]
}
```

Its `catalog.sig`:

```json
{"catalog":"612da889524fa2b7096ad2480399a2c3932cfa71b8b2e4b0687461a50d8e30d8528e39264c3676439f8af997dd64cc1fa42a548a1cf48a726a687075ab128b09","link":"168aeb6102a58aa8d04ff7433619288942547efb553c85fd9ea2739d03316ba8e7ca0e91a407544405c2287e341f8883c1f8a9396178f7aacb395be6326eea74"}
```

Its torrent holds `catalog.json` (1,472 bytes), `catalog.sig` (280 bytes) and Reika's picture,
`pictures/ae4f2d65….webp` (232 bytes). Its infohash is `43c0373a4a80269716a8f6726ab76af70a78e782` (v1)
and `e1f33e7b4b252942a80e29480b878c11c6030d8595754d5b4b754314ca39395a` (v2).

Its DHT pointer's value, bencoded: `d2:ih20:<the 20 bytes of 43c0373a…>3:seqi1767225600ee`.

Its link:
`magnet:?xs=urn:btpk:5113239f32cf987712176a2a173d812752556eda531799c8d0eb5f9c024d6170&s=7265616c6974792d6c617465722d636174616c6f67&xt=urn:btih:43c0373a4a80269716a8f6726ab76af70a78e782&x.pub=npub16f4pauht8cl89sexg9vn6tgdxdwqpzsfmh0dxzd5s8gl7z3lgtmqhe4253&dn=Marie`

And its note on Nostr:

```json
{
  "id": "3d7783d222d1d8f5e404504bc0edf0299ab0dc8cad18f9b140a4b0a5a1f6e48a",
  "pubkey": "d26a1ef2eb3e3e72c32641593d2d0d335c008a09ddded309b481d1ff0a3f42f6",
  "created_at": 1767225600,
  "kind": 32003,
  "tags": [
    ["d", "reality-later-catalog"],
    ["t", "ai-roleplay-card-catalog"],
    ["schema", "1"],
    ["alt", "Character card catalog: Marie"],
    ["publisher", "Marie"],
    ["catalog", "5113239f32cf987712176a2a173d812752556eda531799c8d0eb5f9c024d6170", "reality-later-catalog"],
    ["x", "43c0373a4a80269716a8f6726ab76af70a78e782"],
    ["seq", "1767225600"],
    ["cards", "1", "1"],
    ["published", "1767225600", "1767139200"],
    ["language", "en", "1"],
    ["language", "fr", "1"],
    ["L", "ISO-639-1"],
    ["l", "en", "ISO-639-1"],
    ["l", "fr", "ISO-639-1"],
    ["t", "anime"],
    ["t", "roleplay"],
    ["t", "romance"],
    ["t", "slice-of-life"],
    ["t", "university"]
  ],
  "content": "Cards I write, mostly slice of life.",
  "sig": "8a5606b5ef7c81ce33d3587b18a4d29a8daecaa10a21922853037249cf538659a7650243d6d1209e7db499e2369981601ea50c07f6ee25c9ebc9106baa8b45b1"
}
```


## Keys

A publisher has one secret: their Nostr key (32 bytes, secp256k1), as with
[announcements](card-announcements.md). Everything else is derived from it, so its backup (an `nsec1…`
text) restores everything.

- The **catalog key** is an Ed25519 key (RFC 8032) whose 32-byte seed is
  `HKDF-SHA256(key = Nostr secret, salt = none, info = "reality-later catalog key 1", length = 32)`
  (RFC 5869; no salt means 32 zero bytes). The same Nostr key always gives the same catalog key.
  It's a second key because BEP 44 items are signed with Ed25519, and Nostr's keys sign with BIP-340.
- libtorrent's Python bindings take the private key in its 64-byte form: the SHA-512 of the seed, its
  first byte `& 248`, its 32nd byte `& 127 | 64` (RFC 8032, 5.1.5), the rest as is. The test vectors
  give it.
- The **link** is the BIP-340 signature, by the Nostr key, of
  `SHA-256("reality-later catalog link 1" ‖ catalog public key)`: the ASCII text, then the key's 32
  bytes. It says the catalog key is the publisher's: a catalog checked with it proves whose it is,
  however it was found. Like any BIP-340 signature it SHOULD be made with random auxiliary bytes, and is
  checked, never compared.

A publisher who replaces their Nostr key (a new identity) gets a new catalog key with it: their followers
keep the last catalog of the old one, which no longer changes.


## catalog.json

UTF-8 JSON, one object. The publisher writes it compactly, its keys in the order of the example and the
optional ones only when they have a value; readers accept any JSON that follows [JSON](#json) below.
Its signature is of its exact bytes: nothing is ever rewritten or normalized before checking it.

| Field | Value | Notes |
|---|---|---|
| `format` | `"ai-roleplay-card-catalog"` | What makes it a catalog. |
| `schema` | `1`, a number | This format's version. Apps refuse a schema they don't know. |
| `catalog_key` | 64 lowercase hex digits | The catalog key (Ed25519 public key) that signs it. |
| `publisher` | an object: | |
| `publisher.key` | 64 lowercase hex digits | The publisher's Nostr public key: who they are. |
| `publisher.name` | 1–100 characters, not [empty](#text) | Their current name. |
| `publisher.about` | 2 KiB at most (UTF-8); optional | A few words about them, plain text. |
| `seq` | a whole number from 1 | This catalog's version: when it was made, in Unix seconds, and always more than the publisher's previous catalog's (one more, if the clock says less). |
| `cards` | a list of up to 500 cards | The latest version of each card shared, the most recently published first. May be empty. |

Each card:

| Field | Value | Notes |
|---|---|---|
| `uuid` | a UUID, lowercase, `8-4-4-4-12` | With the publisher's key, the card's identity, for all its versions. Unique in the catalog. |
| `title` | 1–200 characters, not empty | The card's name. |
| `published_name` | 1–100 characters, not empty | The publisher's name when this version was published. |
| `published_at` | a whole number, from 0 to the catalog's `seq` | When this version was published (Unix seconds). |
| `rating` | `"sfw"` or `"nsfw"` | Stated by the publisher, for this card. |
| `spec` | `[a-z0-9_]{1,32}`: `chara_card_v1`, `chara_card_v2`, `chara_card_v3`… | The card's format. |
| `file` | an object: `sha256` (64 lowercase hex digits), `size` (bytes, 1 to 104,857,600) and `extension` (`png`, `json` or `charx`) | The card file, as in [card-announcements.md](card-announcements.md#the-file-and-its-torrent). |
| `infohash` | 40 lowercase hex digits | The card file's torrent (v1), made as that document says. |
| `description` | 32 KiB at most (UTF-8); optional | Plain text. Its first line is the card's: see below. |
| `tags` | a list of strings; optional | The card's tags, [normalized](#card-tags), up to 20. |
| `language` | a two-letter ISO 639-1 code, or `null`; optional | The card's language. Readers reduce a longer tag to its language (`fr-CA` → `fr`), and ignore what isn't one. |
| `trackers` | a list of strings; optional | Up to 5 announce URLs (`udp://`, `http://`, `https://`, 256 bytes at most each), for the card file's torrent. Readers drop the others. |
| `picture` | 64 lowercase hex digits, or `null`; optional | The SHA-256 of the card's picture: `pictures/<sha256>.webp` in the catalog's torrent. Several cards may share one. |

Any other field, at any level, is **ignored**: later versions of this format may add some.

### JSON

Different JSON readers read some texts differently, and the same signed bytes must mean the same thing
to every app. So `catalog.json`, and `catalog.sig`, MUST be:

- UTF-8, without a byte order mark;
- without a key twice in the same object;
- without `NaN`, `Infinity` or `-Infinity` (some readers accept them);
- without a lone surrogate (`\ud800` alone): every string valid Unicode;
- with whole numbers written as such (`1767225600`, not `1767225600.0` or `1.7672256e9`), at most
  2^53 − 1 (what every JSON reader reads exactly). `true` isn't a number.

### Text

- Publishers write text in Unicode NFC, with `\n` for line breaks, without spaces at the ends of names,
  titles and descriptions.
- No string, anywhere in `catalog.json`, may contain a control character (U+0000–U+001F) other than
  tab, line feed and carriage return.
- Lengths are in characters (code points), except descriptions, the about text and trackers (in bytes,
  UTF-8).
- *Spaces* are Unicode's White_Space characters. A name or title of nothing but spaces is *empty*.
- Apps show descriptions and the about text as plain text, never as HTML or Markdown that loads anything.
- A card's description starts with its *first line*: up to its first line break, blank lines before it
  skipped. That's what apps show where cards are listed (cut further if it doesn't fit); the whole
  description goes where one card is shown. Publishers choose that way what a card says at a glance.

### Card tags

Publishers write tags in one form; readers bring every tag to that form again and drop the ones that are
then empty, too long or repeated, without refusing the catalog. A tag holds letters (of any alphabet, with
their accents and marks), digits, and single dashes between them:

1. Unicode NFC, then lowercase;
2. apostrophes (`'` U+0027, `’` U+2019, `ʼ` U+02BC, `` ` `` U+0060, `´` U+00B4) removed;
3. each run of other characters that aren't letters, marks or digits (Unicode categories L, M and N) — spaces,
   `_`, `#`, punctuation, symbols — made one `-`, and none kept at the ends
   (`Slice of Life` → `slice-of-life`, `#Anime` → `anime`, `Call_of_Duty!` → `call-of-duty`,
   `Director's Cut` → `directors-cut`);
4. kept if 1–32 characters long, and not the same as one kept before, nor as `ai-roleplay-card-catalog`, once
   their dashes are removed; at most 20.

**Matching.** Tags are matched — searched, filtered by, hidden — by their *key*: the tag with its dashes
removed. `call-of-duty` and `callofduty` are one tag (key `callofduty`); each card still shows its own
spelling. Two tags of one card with the same key keep the first (step 4).

**Recommended tags.** Tags mean what publishers make them mean, but a shared vocabulary helps people find
and hide cards. Reality Later ships one: [`rpapp/tags.json`](../rpapp/tags.json), common tags by category
(gender, POV, genre, setting, tropes, content warnings), each with a one-line hint. An app may offer them as
tags are typed, and show their hints; the format doesn't require them.

**Order.** A card's tags are kept in the order given, and apps show the first few where cards are listed: the
most telling first. Reality Later asks them by kind and writes them in this order: the franchise the character
is from (or `original`, from none), the character's name, its gender, the POV it's written for, then the
others.


## catalog.sig

UTF-8 JSON, one object, 1 KiB at most, with two fields of 128 lowercase hex digits each:

| Field | Value |
|---|---|
| `catalog` | The Ed25519 signature (RFC 8032, PureEdDSA) of `catalog.json`'s exact bytes, by the catalog key. |
| `link` | The [link](#keys): the BIP-340 signature of SHA-256("reality-later catalog link 1" ‖ the catalog key), by the Nostr key. |

The same catalog key signs the DHT pointer (BEP 44): what BEP 44 signs starts with `3:seq` or `4:salt`,
and a JSON object with `{`, so one can never be taken for the other.


## Cards, versions and withdrawals

- A card is identified by **(publisher key, uuid)**, as with announcements: a card with the same UUID
  in another publisher's catalog is another card.
- A catalog holds the **latest version** of each card. A new version (a new file, title, description,
  tags…) replaces the card's entry in the next catalog; `published_at` says when. Earlier versions
  aren't listed: those who downloaded one keep it, and apps tell them a newer one exists (the same UUID,
  another file).
- A card left out of the next catalog is **withdrawn**: apps no longer list it, nor offer to download
  it, and stop seeding its file unless another card they share has the same file. Those who have it
  keep it.
- A catalog is accepted only if its `seq` is more than the one already held for that publisher: an old
  catalog, sent again by anyone, never brings back a withdrawn card.
- To publish, an app starts from the publisher's current catalog (from the DHT pointer, else their
  note), so that publishing from a second computer, or one restored from the backup, keeps the cards
  published from the first.


## Pictures

One picture per card at most, chosen by the publisher (by default, the card's own picture). Each is:

- square: apps show cards' pictures square, so publishers keep only the part that's seen (Reality Later:
  the character's picture as it's framed in the app, or the middle square of another one). Readers accept
  other shapes, and show their middle square;
- WebP, 512 pixels at most on its longest side, 96 KiB at most;
- named `pictures/<sha256>.webp` in the torrent, `<sha256>` being the SHA-256 of its bytes, as the
  card's `picture` field says;
- without metadata that says anything of the publisher (location, camera): publishers SHOULD encode it
  anew from the pixels.

Apps check each picture before showing it ([Checking a picture](#checking-a-picture)), and show what
they decoded and encoded again, never the bytes received. A picture that doesn't pass is left out; its
card is shown without it.


## The catalog torrent

A **hybrid** torrent (BEP 52: BitTorrent v1 and v2 in one), named `catalog`, with these files only:

| Path | |
|---|---|
| `catalog.json` | 1 byte to 8 MiB (8,388,608 bytes) |
| `catalog.sig` | 1 byte to 1 KiB |
| `pictures/<sha256>.webp` | each picture its cards name, once; 500 at most, 96 KiB each at most |

Hybrid, for two reasons: its **v1 infohash** is what the DHT pointer holds (BEP 46 has 20-byte
infohashes); and **v2** gives each file its own pieces and hashes, so that an app can download
`catalog.json` first, then only the pictures it will show (not those of the cards a follower hides),
and a new version of a catalog reuses the pictures already there.

It is made **the same way every time**, so the same files always make the same torrent. Its info
dictionary is exactly, bencoded:

| Key | Value |
|---|---|
| `file tree` | BEP 52's: `{"catalog.json": {"": {"length": …, "pieces root": …}}, "catalog.sig": {…}, "pictures": {"<sha256>.webp": {…}, …}}` |
| `files` | BEP 52's v1 list, for hybrids: each file in the file tree's order, `{"length": …, "path": [...]}`, each followed by a padding file up to the next piece, the last one too: `{"attr": "p", "length": <n>, "path": [".pad", "<n>"]}` (BEP 47). No padding file after a file whose size is a multiple of 16 KiB. |
| `meta version` | 2 |
| `name` | `catalog` |
| `piece length` | 16384 (16 KiB: v2's block, so each piece is one block) |
| `pieces` | v1's: the SHA-1 of each 16 KiB piece of the files end to end, padding included (zeros) |

- Files are in the order of their paths, compared folder by folder, byte by byte (UTF-8): the order of
  the file tree's keys, which bencoding sorts.
- A file's `pieces root` is the root of a binary Merkle tree of the SHA-256 of its 16 KiB blocks (the
  last one shorter), completed with zero hashes (32 zero bytes) up to a power of two leaves; for a file
  of one block, the SHA-256 of the file.
- Its **piece layers** (outside the info dictionary, BEP 52): for each file of more than one block, its
  blocks' hashes end to end, under its pieces root.
- The v1 infohash is the SHA-1 of the bencoded info dictionary; the v2, its SHA-256.

libtorrent 2.1 makes exactly this with `create_torrent` given the files, 16 KiB pieces and no flags
(checked: [Test vectors](#test-vectors)). The `.torrent` file holds the info dictionary and the piece
layers, without creation date, trackers or comment.

Downloading a catalog, an app gets its description from peers by its v1 infohash (BEP 9), then checks
it ([Checking the torrent](#checking-the-torrent)) before asking for any file. It downloads
`catalog.json` and `catalog.sig` first, checks them, then the pictures it will show. Those who have a
catalog SHOULD seed it (what they have of it): that's how it stays available while its publisher is
away. Everyone in a swarm sees the others' internet addresses.


## The DHT pointer

A BEP 44 mutable item, under the catalog key, with the salt `reality-later-catalog`. Its value is the
dictionary `{"ih": <the catalog's v1 infohash, 20 bytes>, "seq": <the catalog's seq>}`, bencoded.

- **As libtorrent puts it.** BEP 46 puts that dictionary itself in the item. libtorrent's Python
  bindings (`dht_put_mutable_item`) put any value as a byte string: the item's `v` is then the bencoded
  dictionary *as a string* (`46:d2:ih20:…e`). Apps write it that way, and read both: a string holding
  the bencoded dictionary, or the dictionary itself. A BEP 46 client that expects the dictionary won't
  follow the pointer; it still can use the link's `xt`.
- **Its version is the catalog's `seq`**, in the value. BEP 44 has its own sequence number, which
  libtorrent's bindings choose themselves (one more than the item they find, or 1 once it has expired):
  it can start again, so apps don't rely on it.
- **The publisher's app** puts it when the catalog changes, then every hour while it runs: DHT nodes
  may forget an item after 2 hours.
- **Followers** get it when the app starts, every 4 hours, and when someone opens the publisher's page.
  A `seq` more than the catalog they hold means a new catalog: they download it by its infohash, and
  accept it if its `seq` is the pointer's.
- An item whose value isn't this is ignored (`bad_pointer`); other keys in the dictionary are ignored.

When the pointer has expired (a publisher away for more than a couple of hours), apps look at the
publisher's note, then at the link's infohash.


## The Nostr note

Each publisher has one note: a Nostr event of kind **32003**, addressable (30000–39999: relays keep
only the newest per publisher, kind and `d` tag; 32003 recalls 2003, the kind of announcements). It says
where their catalog is, and enough to choose publishers before downloading anything.

`content` is the publisher's about text (2 KiB at most, plain text). Its tags, each once unless said:

| Tag | Value |
|---|---|
| `["d", "reality-later-catalog"]` | Required: one note per publisher. |
| `["t", "ai-roleplay-card-catalog"]` | Required: what relays find the notes by. |
| `["schema", "1"]` | Required: this format's version. |
| `["alt", "Character card catalog: <name>"]` | NIP-31, for apps that don't know the kind. Publishers SHOULD add it. |
| `["publisher", <name>]` | Required: the publisher's name, 1–100 characters, not empty. |
| `["catalog", <catalog key>, "reality-later-catalog"]` | Required: the catalog key (64 lowercase hex digits) and the DHT salt. |
| `["x", <infohash>]` | Required: the latest catalog's v1 infohash (40 lowercase hex digits). |
| `["seq", <seq>]` | Required: the latest catalog's seq (decimal, no leading zero). |
| `["cards", <sfw>, <nsfw>]` | Required: its SFW and NSFW cards, counted apart (decimal, 0–500 each). |
| `["published", <sfw>, <nsfw>]` | When its newest SFW card and its newest NSFW card were published: their `published_at` (decimal, 0 when none, at most `seq`). Publishers write it; readers treat a note without it as saying nothing of when (0, 0). Apps sort publishers by it before downloading their catalog. |
| `["content-warning", "nsfw"]` | NIP-36: when all its cards are NSFW (and there's at least one), so other Nostr apps hide the note. |
| `["language", <code>, <count>]` | One per language of its cards, with how many cards: the most first, up to 40. |
| `["L", "ISO-639-1"]`, `["l", <code>, "ISO-639-1"]` | NIP-32: the same languages, without counts, so relays can filter by them. |
| `["t", <tag>]` | Every tag its cards use, the most used first (then alphabetically), up to 80: any card's tag leads to its publisher. |

Any other tag is ignored. 250 tags and 48 KiB (as compact JSON) at most. Publishers write the tags in the
order of the example.

- **Sent** by the publisher's app when the catalog changes, and once a day while it runs (a new event
  each time, with a new `created_at`), to the relays it writes to. A note lost by a relay is replaced
  by the next. Each note MUST be dated after the publisher's last one: of two notes of the same second,
  relays keep the one with the smaller id, which may be the older.
- **Sent again by followers.** Anyone can send a signed event, which stays its author's. Once a day, a
  follower's app checks that its relays have the publisher's newest note, and sends it to those that
  don't: the catalog stays findable while its publisher is away.
- **Read** with `{"kinds": [32003], "#t": ["ai-roleplay-card-catalog"]}`, and one publisher's with
  `"authors": [<pubkey>]` added. Relays answer with one note per publisher.
- **A hint only.** Signed by the Nostr key, the note proves that the catalog key is the publisher's;
  its infohash, seq, counts, languages and tags are what the publisher said, until the catalog itself
  is downloaded and checked.


## The link

What a publisher gives out to be followed (a forum, a friend): BEP 46's magnet link, with more.

```
magnet:?xs=urn:btpk:<catalog key>&s=<salt, in hex>&xt=urn:btih:<infohash>&x.pub=<npub>&dn=<name>
```

| Parameter | Value | |
|---|---|---|
| `xs` | `urn:btpk:` and the catalog key, 64 hex digits | Required (BEP 46). |
| `s` | `7265616c6974792d6c617465722d636174616c6f67`: the salt, `reality-later-catalog`, in hex | Required (BEP 46). |
| `xt` | `urn:btih:` and the latest catalog's v1 infohash, when the link was made | Optional: for when the pointer and the note can't be found. |
| `x.pub` | the publisher's Nostr public key, as an npub (NIP-19) | Optional: to find their note. |
| `dn` | their name, percent-encoded | Optional: shown until the catalog arrives (100 characters at most). |

Readers take parameters in any order, keys in any case, and ignore those they don't know. The link
never expires: the catalog key stays the same as long as the publisher keeps their Nostr key. Apps
find the latest catalog by the DHT pointer, then by the note, then by `xt`; the catalog they accept is
the one whose key is the link's, and whose publisher is `x.pub`'s when it's given.


## Checking a catalog

An app checks `catalog.json` and `catalog.sig`, in this order, and refuses the catalog with the first
problem found. It knows the catalog key it asked for (the pointer's, the link's, the note's), and
usually the publisher too (the note's, the link's), and the `seq` it already holds.

1. `too_large`: `catalog.json` over 8 MiB, or `catalog.sig` over 1 KiB.
2. `bad_signature_file`: `catalog.sig` isn't a JSON object with `catalog` and `link`, each 128
   lowercase hex digits.
3. `malformed`: `catalog.json` isn't UTF-8, or isn't one JSON object, or breaks a rule of
   [JSON](#json).
4. `control_character`: see [Text](#text).
5. `not_a_catalog`: its `format` isn't `ai-roleplay-card-catalog`.
6. `missing_field:schema`, `unsupported_schema`: its schema isn't the number 1.
7. `missing_field:catalog_key`, `bad_catalog_key`, `wrong_catalog_key` (not the key asked for).
8. `bad_signature`: `catalog`, in `catalog.sig`, isn't the catalog key's signature of `catalog.json`.
9. `missing_field:publisher`, `bad_publisher` (not an object), `missing_field:publisher.key`,
   `bad_publisher_key`, `wrong_publisher` (not the publisher expected).
10. `bad_link`: `link`, in `catalog.sig`, isn't the publisher's signature of the catalog key.
11. `blocked`: the app's user blocked the publisher.
12. `missing_field:seq`, `bad_seq`, `from_the_future` (more than 15 minutes after the app's clock),
    `not_newer` (not more than the seq held).
13. `missing_field:publisher.name`, `empty:publisher.name`, `too_long:publisher.name`, `bad_about`,
    `too_long:about`.
14. `missing_field:cards`, `bad_cards` (not a list), `too_many_cards`.
15. Each card, in order, `card:` and: `not_an_object`; `missing_field:<name>` for `uuid`, `title`,
    `published_name`, `published_at`, `rating`, `spec`, `file`, `infohash`; then their values:
    `bad_uuid`, `empty:title`, `too_long:title`, `empty:published_name`, `too_long:published_name`,
    `bad_published_at`, `bad_rating`, `bad_spec`, `bad_file`, `file_too_big`, `bad_infohash`,
    `bad_description`, `too_long:description`, `bad_tags`, `bad_language`, `bad_trackers`,
    `bad_picture` (a value of the wrong type or form, for the optional ones); then
    `card:duplicate_uuid`.

Then, without refusing it: each card's tags are normalized, its trackers filtered, its language reduced
to two letters or ignored. One bad card refuses the whole catalog: a catalog is the publisher's
statement of all their cards, taken whole or not at all.

The catalog then counts only once the files of its torrent are known to hold each picture its cards
name (`missing_picture` otherwise).

### Checking the torrent

From its description alone, before any file is downloaded (padding files aside), apps refuse a catalog
torrent:

- `bad_torrent_name`: not named `catalog`;
- `unexpected_file`: a file other than `catalog.json`, `catalog.sig` and `pictures/<64 lowercase hex
  digits>.webp`;
- `missing_file:catalog.json`, `missing_file:catalog.sig`;
- `too_big:catalog.json`, `too_big:catalog.sig`, `too_big:picture`: over their limits;
- `too_many_pictures`: more than 500;
- `too_big:catalog`: over 64 MiB in all (the limits above already keep it under 55 MiB).

Pictures that no card names aren't downloaded.

### Checking a picture

Each picture, once downloaded, before it's decoded:

1. `too_big:picture`: over 96 KiB;
2. `picture_mismatch`: its SHA-256 isn't its name's;
3. `not_webp`: it doesn't start as a WebP file does (`RIFF`, 4 bytes, `WEBP`);
4. `picture_too_large`: its header says more than 512 pixels on a side;
5. `bad_picture`: it doesn't decode.

Then apps decode it (an animated WebP: its first frame) and encode it again, without its metadata: that
is what they show.

### Checking a note

As an announcement is checked ([card-announcements.md](card-announcements.md#checking-a-publication)),
in this order: `malformed`; `too_large` (over 48 KiB or 250 tags); `wrong_kind` (not 32003);
`not_a_catalog` (no `["t", "ai-roleplay-card-catalog"]`); `missing_tag:schema`, `duplicate_tag:schema`,
`unsupported_schema`; `control_character`; `id_mismatch`; `bad_signature`; `from_the_future`;
`blocked`; then `missing_tag:<name>` or `duplicate_tag:<name>` for `d`, `publisher`, `catalog`, `x`,
`seq` and `cards`; then `bad_d` (not `reality-later-catalog`), `empty:publisher`, `too_long:publisher`,
`bad_catalog_key`, `bad_salt`, `bad_infohash`, `bad_seq`, `bad_cards`, `too_long:about`; then, for the
optional `published` tag, `duplicate_tag:published` and `bad_published` (not two decimal dates, or one after
`seq`).

Then, without refusing it: `language` tags that aren't a two-letter code and a count are ignored (the
first of each code counts, 40 at most); `t` tags are normalized as card tags, 80 at most.

### Checking a link

`not_a_link` (not a magnet link with `xs=urn:btpk:`), `bad_catalog_key`, `bad_salt` (missing, or not
`reality-later-catalog`), `bad_infohash` (an `xt` that isn't `urn:btih:` and 40 hex digits),
`bad_publisher_key` (an `x.pub` that isn't an npub).


## Limits

| | |
|---|---|
| Cards in a catalog | 500 |
| `catalog.json` | 8 MiB |
| `catalog.sig` | 1 KiB |
| Picture | WebP, 512 pixels on its longest side, 96 KiB |
| Whole catalog | 64 MiB (the limits above keep it under 55 MiB) |
| Title | 1–200 characters |
| Names (publisher, published) | 1–100 characters |
| Description | 32 KiB (UTF-8) |
| About text | 2 KiB (UTF-8) |
| Card tags | 20, of 1–32 characters |
| Trackers | 5, of 256 bytes at most |
| Card file | 1 byte to 100 MiB |
| `seq`, dates | at most 15 minutes ahead of the app's clock |
| Note | 48 KiB, 250 tags; 80 card tags, 40 languages |

A catalog can't hold 500 cards with the longest descriptions (that would be nearly 16 MiB): publishing apps
say so when a catalog would go over 8 MiB. Typical descriptions take a few KiB.


## Changes

- Apps ignore the fields of `catalog.json` and the note's tags they don't know: a later version can add
  some (a catalog recommending other publishers, say) with schema 1 still, and older apps keep reading.
- `schema` changes only for a change that older apps would misread. They then refuse those catalogs
  (and skip those notes) until updated.
- A publisher's next catalog may use a newer schema: followers with an older app keep the last one they
  could read.


## Test vectors

[`tests/card_catalogs.json`](../tests/card_catalogs.json), made by
[`tools/make_catalog_vectors.py`](../tools/make_catalog_vectors.py), has:

- two publishers' keys: the Nostr key, the catalog key's seed and public key, its libtorrent form, the
  link's message and signature;
- the card files' SHA-256 and infohashes, and the pictures (in base64);
- 6 valid catalogs, with what an app reads of each (`expected`): the example, its next version (a card
  updated, one withdrawn, one added), another publisher's (the same UUID and file: another card; all
  NSFW), an empty one, one with what readers tolerate (unknown fields, tags to normalize, a language
  with a region, trackers to filter, `null`s), and one dated 15 minutes ahead;
- for the first four: their torrent (files, info dictionary, infohashes, piece layers), DHT pointer
  (its value, as stored, what BEP 44 signs for seq 1 and its signature), note (with `expected`) and link;
- 75 invalid catalogs, 25 invalid notes, 7 invalid links, 10 invalid torrents, 5 invalid pictures and 6
  invalid pointer values, each with one problem and the code it's refused with: every code above but
  `blocked`, `too_large`, `too_many_cards`, `too_many_pictures` and `too_big:catalog` (which depend on
  the app's user, take megabytes, or can't happen within the other limits: the app's tests check the
  first four), and a catalog whose torrent lacks a picture
  (`missing_picture`);
- `now`, the time to check them against.

Its two Nostr keys are the **public test keys** of the announcements' vectors: never publish with them,
nor with their catalog keys. Signatures were made with no auxiliary randomness (BIP-340), so they can be
made again identically; Ed25519's are always the same.

They were made with Python's `hashlib` and `hmac`, a bencoder, `cryptography` (Ed25519) and coincurve
(BIP-340); and checked with other implementations: libsodium (PyNaCl 1.6.2) finds the same catalog keys
and accepts the Ed25519 signatures; BIP-340's reference code accepts the links; rust-nostr (nostr-sdk
0.45.2) finds the same note ids and accepts their signatures; libtorrent 2.1.3 makes the same torrents
(info dictionary and piece layers), and in a DHT of its own sessions, puts and gets the pointer with the
64-byte key, its signature checked by the catalog's public key.
