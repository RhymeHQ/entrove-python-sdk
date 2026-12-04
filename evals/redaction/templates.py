"""Ticket templates in three families written in different styles, so a detector tuned on `dev` is checked on `test`
and `fresh`.

`dev`: tidy support emails. A greeting, one or two body paragraphs, a sign-off and signature, sometimes a forwarded
header, an intake form, an internal note or a side conversation with an issuer.

`test`: everything else a ticket holds. Chat transcripts with timestamps, quoted replies (`>`), `key: value` and
JSON-ish intake dumps, terse lowercase messages, shorthand internal notes, Outlook-style "Original Message" headers.

`fresh`: usernames, PINs and gift codes only, in styles neither of the others uses (see `FRESH`).

Holes are slots in `generate._SLOTS`. No template may contain a square bracket, except around a slot of digits, so a
placeholder in the redacted text is never confused with the ticket's own text.
"""

from __future__ import annotations

import random

LANG_WEIGHTS = {"en": 40, "da": 12, "de": 10, "fr": 10, "es": 10, "nl": 9, "pl": 9}

type Family = dict[str, dict[str, list[str]]]

# --- dev: tidy support emails -----------------------------------------------------------------------------------------

DEV: Family = {
    "en": {
        "greet": [
            "Hi there,\n\n",
            "Hello,\n\nMy name is {full} and ",
            "Dear Runa team,\n\nThis is {first} writing about my order. ",
            "Hi {agent},\n\nThanks for getting back to me. ",
            "Good morning,\n\nI'm writing on behalf of my partner {other_full}. ",
            "Hey,\n\n",
        ],
        "body": [
            "I bought a {n_brand} gift card for {n_amount} on {n_date} (order {order_id}) but the code {gift_code} "
            "says it has already been redeemed. ",
            "My payout link {payout_link} shows error {n_error} when I open it. Could you send a new one to {email}? ",
            "The card number is {card} and the PIN is {pin}. It was declined at the till with {n_error}. ",
            "Please refund to my account: IBAN {iban}. The name on the account is {full}. ",
            "You can reach me on {phone} any time after 5pm, or by email at {email}. ",
            "My new address is {address}, please update it before you post the replacement card. ",
            "For verification my date of birth is {dob} and my national ID number is {nid}. ",
            "Sort code {sort_code}, account number {account}, account holder {full}. ",
            "I think {other_first} redeemed it by mistake, her email is {other_email}. ",
            "The transaction reference from the shop was {shop_ref} and the serial on the back is {serial}. ",
            "I was told in ticket {n_ticket} that {n_kb} would show the balance, but the app ({n_version}) crashes. ",
            "My username on the rewards site is {username}, if that helps you find the account. ",
            "Unfortunately {first_poss} card still shows {n_amount} even after {n_time} today. ",
            "Product {n_sku} was in the {n_kb} but I never received it. ",
        ],
        "close": [
            "\n\nThanks,\n{first}",
            "\n\nKind regards,\n{full}\n{phone}",
            "\n\nBest wishes,\n{full}\n{address_ml}",
            "\n\nCheers, {first_lc}",
            "\n\nMany thanks\n{initial_last}\nSent from my iPhone",
            "\n\nRegards,\n\n{full}\nMobile: {phone}\nEmail: {email}",
        ],
    },
    "da": {
        "greet": [
            "Hej,\n\n",
            "Hej {agent},\n\nTak for svaret. ",
            "Kære Runa,\n\nMit navn er {full}, og ",
            "Hej med jer\n\n",
        ],
        "body": [
            "jeg har købt et gavekort fra {n_brand} til {n_amount} den {n_date}, ordre {order_id}, men koden {gift_code} "
            "virker ikke. ",
            "Mit CPR-nummer er {nid} og min fødselsdato er {dob}. ",
            "I kan ringe til mig på {phone} eller skrive til {email}. ",
            "Min adresse er {address}. ",
            "Udbetalingen skal gå til reg.nr. {sort_code} konto {account}, eller IBAN {iban}. ",
            "Linket {payout_link} giver fejlen {n_error}. ",
            "Kortnummer {card}, pinkode {pin}. Det blev afvist i butikken. ",
            "Min søster {other_full} har også fået et kort, hendes mail er {other_email}. ",
            "Det er {first_poss} gavekort, serienummer {serial}. ",
        ],
        "close": [
            "\n\nMed venlig hilsen\n{full}",
            "\n\nVh {first}",
            "\n\nHilsen\n{full}\nTlf. {phone}",
            "\n\nMvh. {first_lc}",
        ],
    },
    "de": {
        "greet": [
            "Hallo,\n\n",
            "Sehr geehrte Damen und Herren,\n\nmein Name ist {full} und ",
            "Hallo {agent},\n\n",
            "Guten Tag,\n\n",
        ],
        "body": [
            "ich habe am {n_date} eine {n_brand} Geschenkkarte über {n_amount} gekauft (Bestellung {order_id}). Der "
            "Gutscheincode {gift_code} wird abgelehnt. ",
            "Meine Adresse lautet {address}. ",
            "Sie erreichen mich unter {phone} oder per E-Mail an {email}. ",
            "Geburtsdatum: {dob}, Steuer-ID {nid}. ",
            "Bitte überweisen Sie den Betrag auf IBAN {iban}, Kontoinhaber {full}. ",
            "Der Auszahlungslink {payout_link} zeigt den Fehler {n_error}. ",
            "Kartennummer {card}, PIN {pin}. ",
            "Herr {last} aus der Buchhaltung hat mir gesagt, ich soll mich melden. ",
            "Die Karte gehört eigentlich {first_poss} Bruder. ",
        ],
        "close": [
            "\n\nMit freundlichen Grüßen\n{full}",
            "\n\nViele Grüße\n{first}",
            "\n\nLG {first_lc}",
            "\n\nBeste Grüße\n{full}\nTel. {phone}",
        ],
    },
    "fr": {
        "greet": ["Bonjour,\n\n", "Bonjour {agent},\n\n", "Madame, Monsieur,\n\nJe m'appelle {full} et ", "Salut,\n\n"],
        "body": [
            "j'ai acheté une carte cadeau {n_brand} de {n_amount} le {n_date} (commande {order_id}) mais le code "
            "{gift_code} ne fonctionne pas. ",
            "Mon adresse est {address}. ",
            "Vous pouvez me joindre au {phone} ou par mail : {email}. ",
            "Je suis née le {dob}, numéro de sécurité sociale {nid}. ",
            "Merci de rembourser sur mon IBAN {iban} au nom de {full}. ",
            "Le lien {payout_link} affiche l'erreur {n_error}. ",
            "Numéro de carte {card}, code PIN {pin}. ",
            "C'est la carte de Mme {last}, ma mère. ",
        ],
        "close": [
            "\n\nCordialement,\n{full}",
            "\n\nMerci d'avance\n{first}",
            "\n\nBien à vous,\n{full}\n{phone}",
            "\n\nBonne journée, {first_lc}",
        ],
    },
    "es": {
        "greet": ["Hola,\n\n", "Buenos días,\n\nMe llamo {full} y ", "Hola {agent},\n\n", "Estimados señores:\n\n"],
        "body": [
            "compré una tarjeta regalo de {n_brand} por {n_amount} el {n_date} (pedido {order_id}) y el código "
            "{gift_code} no funciona. ",
            "Mi dirección es {address}. ",
            "Podéis llamarme al {phone} o escribirme a {email}. ",
            "Mi DNI es {nid} y mi fecha de nacimiento es {dob}. ",
            "Por favor, haced el reembolso al IBAN {iban}, titular {full}. ",
            "El enlace {payout_link} da el error {n_error}. ",
            "Número de tarjeta {card}, PIN {pin}. ",
            "La tarjeta es de mi hermana {other_full}, su correo es {other_email}. ",
        ],
        "close": [
            "\n\nUn saludo,\n{full}",
            "\n\nGracias,\n{first}",
            "\n\nAtentamente,\n{full}\nTel.: {phone}",
            "\n\nsaludos {first_lc}",
        ],
    },
    "nl": {
        "greet": ["Hallo,\n\n", "Beste {agent},\n\n", "Goedemiddag,\n\nMijn naam is {full} en ", "Hoi,\n\n"],
        "body": [
            "ik heb op {n_date} een {n_brand} cadeaukaart van {n_amount} gekocht (bestelling {order_id}) maar de code "
            "{gift_code} werkt niet. ",
            "Mijn adres is {address}. ",
            "U kunt mij bellen op {phone} of mailen naar {email}. ",
            "Mijn BSN is {nid} en mijn geboortedatum is {dob}. ",
            "Graag terugstorten op IBAN {iban} t.n.v. {full}. ",
            "De link {payout_link} geeft foutmelding {n_error}. ",
            "Kaartnummer {card}, pincode {pin}. ",
            "Het is {first_poss} kaart, het serienummer is {serial}. ",
        ],
        "close": [
            "\n\nMet vriendelijke groet,\n{full}",
            "\n\nGroetjes,\n{first}",
            "\n\nMvg {full}\n{phone}",
            "\n\ngr {first_lc}",
        ],
    },
    "pl": {
        "greet": ["Dzień dobry,\n\n", "Witam,\n\nNazywam się {full} i ", "Cześć {agent},\n\n", "Szanowni Państwo,\n\n"],
        "body": [
            "kupiłam kartę podarunkową {n_brand} za {n_amount} w dniu {n_date} (zamówienie {order_id}), ale kod "
            "{gift_code} nie działa. ",
            "Mój adres to {address}. ",
            "Proszę dzwonić pod numer {phone} albo pisać na {email}. ",
            "Mój PESEL to {nid}, data urodzenia {dob}. ",
            "Proszę o zwrot na konto {account} lub IBAN {iban}, właściciel {full}. ",
            "Link {payout_link} pokazuje błąd {n_error}. ",
            "Numer karty {card}, PIN {pin}. ",
        ],
        "close": ["\n\nPozdrawiam,\n{full}", "\n\nZ poważaniem\n{full}\ntel. {phone}", "\n\nDzięki, {first}"],
    },
    # Written by agents and tools, in English whatever the customer's language.
    "shared": {
        "fwd": [
            "---------- Forwarded message ---------\nFrom: {full} <{email}>\nDate: {n_date}\nSubject: Re: "
            "{n_brand} gift card\nTo: {support_email}\n\n",
            "Begin forwarded message:\n\nFrom: {other_full} <{other_email}>\nTo: {full} <{email}>\nSubject: your "
            "voucher\n\n",
        ],
        "form": [
            "Ticket form\nName: {full}\nEmail: {email}\nPhone: {phone}\nOrder ID: {order_id}\nCard last 4: 1234\n"
            "Product: {n_sku}\n\n",
            "Cardholder Name: {full}\nCard Number: {card}\nDate of birth: {dob}\nIssue: Payout link expired "
            "({n_error})\n\n",
            "Requester: {full} ({email})\nReward link: {payout_link}\nShop reference: {shop_ref}\n\n",
        ],
        "note": [
            "\n\nInternal note ({agent}): verified {first} via DOB {dob} and postcode. Order {order_id} shows "
            "{n_error}, reissued under {n_ticket}.",
            "\n\nInternal note: customer {full} called from {phone}. Checked {n_kb}, the code {gift_code} was "
            "redeemed at {n_time} on {n_date}.",
            "\n\nNote from {agent_full}: issuer confirmed card {card} is active, balance {n_amount}. Escalating to "
            "Tier 2.",
            "\n\nInternal: {first_poss} payout to IBAN {iban} bounced with {n_error}. Asked for new details.",
        ],
        "side": [
            "\n\nSide conversation with issuer:\nHi team, could you check serial {serial} for our customer {full}? "
            "Order {shop_ref}, amount {n_amount}. Thanks, {agent}",
            "\n\nSide conversation:\nTo: {support_email}\nPlease cancel PIN {pin} on card {card} for {full}, "
            "reported stolen on {n_date}.",
        ],
    },
}


def compose_dev(rng: random.Random, family: Family, lang: str) -> list[str]:
    parts, shared = family[lang], family["shared"]
    out: list[str] = []
    if rng.random() < 0.2:
        out.append(rng.choice(shared["form"]))
    if rng.random() < 0.15:
        out.append(rng.choice(shared["fwd"]))
    out.append(rng.choice(parts["greet"]))
    out += rng.sample(parts["body"], rng.randint(2, 3))
    out.append(rng.choice(parts["close"]))
    if rng.random() < 0.35:
        out.append(rng.choice(shared["note"]))
    if rng.random() < 0.15:
        out.append(rng.choice(shared["side"]))
    return out


# --- test: chats, quotes, dumps and shorthand -------------------------------------------------------------------------

TEST: Family = {
    "en": {
        "chat": [
            "{n_time} {first_lc}: hi my code doesnt work\n{n_time} {agent}: Sorry to hear that! Can you share the "
            "order number?\n{n_time} {first_lc}: {order_id}\n",
            "{n_time} Visitor ({full}): the link u sent {payout_link} is dead\n{n_time} Bot: Please enter your email\n"
            "{n_time} Visitor ({full}): {email}\n",
            "{n_time} {agent}: Thanks {first}, and the PIN on the back?\n{n_time} {first}: its {pin} and the long "
            "number is {serial}\n",
            "{n_time} {full}: call me pls {phone}\n{n_time} {agent}: Will do. Is {address} still correct?\n",
        ],
        "quote": [
            "On {n_date} at {n_clock}, {full} <{email}> wrote:\n> card no {card}\n> exp 09/28 cvv {pin}\n> please help\n",
            "-----Original Message-----\nFrom: {last_first} <{email}>\nSent: {n_date}\nSubject: refund\n\nsend it "
            "to {iban} pls. acc holder {full}\n",
            "> {first} wrote:\n> my id number is {nid}, dob {dob}\n> ok?\n",
        ],
        "dump": [
            'intake: {"requester_name": "{full}", "requester_email": "{email}", "phone": "{phone}", '
            '"order": "{order_id}", "product": "{n_sku}"}\n',
            "crm> err {n_error} | case {n_ticket} | addr1 {address} | born {dob} | holder {full}\n",
            "CSV row: {n_date},{full},{email},{shop_ref},{n_amount},{n_error}\n",
            "lookup result: pan={card} pin={pin} url={payout_link} status=ACTIVE balance={n_amount}\n",
        ],
        "terse": [
            "voucher {gift_code} not working on {n_brand}. app {n_version}\n",
            "{full_lc} here - new bank details are a/c no. {account}, branch {sort_code}, can u switch my payouts\n",
            "its for {other_first} not me. her mail {other_email}\n",
            "reset mail never gets to {email}?? i log in as {username}\n",
            "no idea why {n_kb} says {n_amount} left. {first_lc}\n",
            "same as {n_ticket} - {first_poss} card again\n",
        ],
        "note": [
            "note: cx {full} dob {dob} - id ok. reissued {order_id} after {n_error}.\n",
            "agent note // {agent}: pinged issuer re serial {serial}, ref {shop_ref}. cx mob {phone}.\n",
            "escalated: {initial_last} disputes charge, IBAN on file {iban}\n",
        ],
    },
    "da": {
        "chat": [
            "{n_time} {first_lc}: hej koden virker ikke\n{n_time} {agent}: Det er jeg ked af. Hvad er ordrenummeret?\n"
            "{n_time} {first_lc}: {order_id}\n",
            "{n_time} {full}: ring til mig på {phone}\n{n_time} {agent}: Selvfølgelig, er adressen stadig {address}?\n",
        ],
        "quote": ["Den {n_date} kl. {n_clock} skrev {full} <{email}>:\n> mit cpr er {nid}\n> og pinkoden {pin}\n"],
        "dump": [
            "navn={full}; email={email}; tlf={phone}; fødselsdato={dob}; fejl={n_error}\n",
            "udbetaling: {iban} eller kontonr {account}, regnr {sort_code}\n",
        ],
        "terse": [
            "gavekort {gift_code} virker ikke i {n_brand}\n",
            "det er {first_poss} kort, ikke mit\n",
            "link {payout_link} udløbet\n",
        ],
        "note": ["note: kunde {full} verificeret via cpr {nid}. ny ordre {order_id}.\n"],
    },
    "de": {
        "chat": [
            "{n_time} {first_lc}: hallo der code geht nicht\n{n_time} {agent}: Das tut mir leid. Bestellnummer?\n"
            "{n_time} {first_lc}: {order_id}\n",
            "{n_time} {full}: bitte rückruf {phone}\n{n_time} {agent}: Gerne. Lieferadresse noch {address}?\n",
        ],
        "quote": ["Am {n_date} um {n_clock} schrieb {full} <{email}>:\n> Karte {card}\n> PIN {pin}\n"],
        "dump": [
            "name={full}; email={email}; geburtsdatum={dob}; steuer_id={nid}; fehler={n_error}\n",
            "Erstattung: {iban} / Inhaber {last_first}\n",
        ],
        "terse": [
            "gutschein {gift_code} geht nicht bei {n_brand}\n",
            "ist {first_poss} karte nicht meine\n",
            "link {payout_link} abgelaufen, app {n_version}\n",
        ],
        "note": ["notiz: kunde {full} verifiziert, neue bestellung {order_id} nach {n_error}.\n"],
    },
    "fr": {
        "chat": [
            "{n_time} {first_lc}: bonjour le code marche pas\n{n_time} {agent}: Désolé ! Le numéro de commande ?\n"
            "{n_time} {first_lc}: {order_id}\n",
            "{n_time} {full}: rappelez moi au {phone}\n{n_time} {agent}: Bien sûr. Adresse toujours {address} ?\n",
        ],
        "quote": ["Le {n_date} à {n_clock}, {full} <{email}> a écrit :\n> carte {card}\n> code {pin}\n"],
        "dump": [
            "nom={full}; email={email}; naissance={dob}; nir={nid}; erreur={n_error}\n",
            "remboursement: {iban} / titulaire {last_first}\n",
        ],
        "terse": [
            "bon d'achat {gift_code} refusé chez {n_brand}\n",
            "c'est pour {other_first}, mail {other_email}\n",
            "lien {payout_link} expiré\n",
        ],
        "note": ["note: cliente {full} vérifiée, nouvelle commande {order_id} après {n_error}.\n"],
    },
    "es": {
        "chat": [
            "{n_time} {first_lc}: hola el codigo no va\n{n_time} {agent}: ¡Lo siento! ¿Número de pedido?\n"
            "{n_time} {first_lc}: {order_id}\n",
            "{n_time} {full}: llamadme al {phone}\n{n_time} {agent}: Claro. ¿Sigue siendo {address}?\n",
        ],
        "quote": ["El {n_date} a las {n_clock}, {full} <{email}> escribió:\n> tarjeta {card}\n> pin {pin}\n"],
        "dump": [
            "nombre={full}; email={email}; nacimiento={dob}; dni={nid}; error={n_error}\n",
            "reembolso: {iban} / titular {last_first}\n",
        ],
        "terse": [
            "cupón {gift_code} no vale en {n_brand}\n",
            "es para {other_first}, correo {other_email}\n",
            "enlace {payout_link} caducado\n",
        ],
        "note": ["nota: cliente {full} verificado, nuevo pedido {order_id} tras {n_error}.\n"],
    },
    "nl": {
        "chat": [
            "{n_time} {first_lc}: hoi de code werkt niet\n{n_time} {agent}: Vervelend! Wat is het bestelnummer?\n"
            "{n_time} {first_lc}: {order_id}\n",
            "{n_time} {full}: bel me op {phone}\n{n_time} {agent}: Prima. Is het adres nog {address}?\n",
        ],
        "quote": ["Op {n_date} om {n_clock} schreef {full} <{email}>:\n> kaart {card}\n> pincode {pin}\n"],
        "dump": [
            "naam={full}; email={email}; geboortedatum={dob}; bsn={nid}; fout={n_error}\n",
            "terugbetaling: {iban} t.n.v. {last_first}\n",
        ],
        "terse": [
            "cadeaucode {gift_code} werkt niet bij {n_brand}\n",
            "is {first_poss} kaart\n",
            "link {payout_link} verlopen\n",
        ],
        "note": ["notitie: klant {full} geverifieerd, nieuwe bestelling {order_id} na {n_error}.\n"],
    },
    "pl": {
        "chat": [
            "{n_time} {first_lc}: dzien dobry kod nie dziala\n{n_time} {agent}: Przykro mi! Numer zamówienia?\n"
            "{n_time} {first_lc}: {order_id}\n",
            "{n_time} {full}: prosze o telefon {phone}\n{n_time} {agent}: Jasne. Adres nadal {address}?\n",
        ],
        "quote": ["W dniu {n_date} o {n_clock} {full} <{email}> napisał(a):\n> karta {card}\n> pin {pin}\n"],
        "dump": [
            "imie_nazwisko={full}; email={email}; data_ur={dob}; pesel={nid}; blad={n_error}\n",
            "zwrot: {account} / {iban} / {last_first}\n",
        ],
        "terse": [
            "kod {gift_code} nie działa w {n_brand}\n",
            "to dla {other_first}, mail {other_email}\n",
            "link {payout_link} wygasł\n",
        ],
        "note": ["notatka: klient {full} zweryfikowany, nowe zamówienie {order_id} po {n_error}.\n"],
    },
    "shared": {
        "header": [
            "{n_time} - chat started from help centre - case no. {n_ticket}\n",
            "Requester: {last_first} | Channel: chat | Brand: {n_brand}\n",
            "Subject: FW: {n_kb} question from {full_lc}\n",
        ],
    },
}


def compose_test(rng: random.Random, family: Family, lang: str) -> list[str]:
    parts = family[lang]
    out = [rng.choice(family["shared"]["header"])]
    kinds = ["chat", "quote", "dump", "terse", "note"]
    for kind in rng.sample(kinds, rng.randint(2, 4)):
        out.append(rng.choice(parts[kind]) + "\n")
    # English agents' notes and tool dumps sit in tickets in every language.
    if lang != "en" and rng.random() < 0.4:
        out.append(rng.choice(family["en"][rng.choice(["note", "dump"])]))
    return out


# --- fresh: usernames, PINs and gift codes, held out again ------------------------------------------------------------
#
# Written blind, after `test` had been read for these three kinds, in styles neither family uses: SMS shorthand, bare
# answers to an agent's question, bulleted and numbered lists, values in quotes, backticks or brackets, codes spaced
# out or broken over two lines, form dumps, CSV and YAML exports, query strings and tool calls.

FRESH: Family = {
    "en": {
        "sms": [
            "SMS from {phone}: hi its {first_lc}. vchr {gift_code} rejected, says {n_error}. pin was {pin} if u need\n",
            "txt: card fine but code {gift_lc} not taking?? bought {n_date} for {n_amount}\n",
            "sms> pls block it. sec code {otp} - i did NOT ask for that\n",
            "{first_lc} (sms): my acct {handle} wont open since update {n_version}\n",
        ],
        "reply": [
            "{agent}: What's printed under the silver strip?\n{first}: {gift_code}\n{agent}: And the four digits "
            "beside it?\n{first}: {pin}\n",
            "{agent}: Which account did you sign up with in the app?\n{first}: {handle}\n{agent}: Thanks, I can see "
            "{n_ticket} on it.\n",
            "{agent}: Can you read me the digits on the back?\n{first}: {cvv}\n",
            "> Could you copy the code from the email exactly as it appears?\nsure, here:\n{gift_split}\nit was "
            "{n_amount}\n",
            "{agent}: To confirm it's you, what number did we just text?\n{first}: {otp}\n",
        ],
        "list": [
            "Things I tried:\n- redeemed {gift_code} on {n_brand}\n- typed the pin {pin_spaced}\n- got {n_error} both "
            "times\n",
            "details:\n* user: {handle}\n* voucher: `{gift_code}`\n* product {n_sku}\n",
            '1) account name {username}\n2) gift voucher "{gift_code}"\n3) value {n_amount}\n',
        ],
        "inline": [
            "the code is `{gift_code}` (copied from the PDF, app {n_version})\n",
            "Signed in under '{username}' and tried «{gift_lc}», nothing happens. Ref {n_ticket}.\n",
            "PIN [{pin_bracketed}] / CVC [{cvv_bracketed}], please keep these private\n",
            "My handle there is ({handle}) and the voucher reads {gift_spaced}.\n",
        ],
    },
    "da": {
        "sms": [
            "sms fra {first_lc}: koden {gift_code} går ikke igennem, fejl {n_error}. pin {pin}\n",
            "hej, mit brugernavn er {handle} og jeg kan ikke komme ind efter opdatering {n_version}\n",
        ],
        "reply": [
            "{agent}: Hvad står der under skrabefeltet?\n{first}: {gift_code}\n{agent}: Og de fire cifre ved siden "
            "af?\n{first}: {pin_spaced}\n",
            "{agent}: Hvilken konto er du logget ind med?\n{first}: {username}\n",
            "{agent}: Hvad var koden i den sms vi lige sendte?\n{first}: {otp}\n",
        ],
        "list": ["Det har jeg prøvet:\n- gavekort {gift_spaced}\n- sikkerhedskode {cvv}\n- beløb {n_amount}\n"],
        "inline": [
            "Koden «{gift_lc}» står i mailen fra {n_date}, men den bliver afvist\n",
            "kontrolcifrene bag på kortet: [{cvv_bracketed}]\n",
        ],
    },
    "de": {
        "sms": [
            "SMS von {first_lc}: gutschein {gift_lc} klappt nicht, fehler {n_error}\n",
            "bin als {handle} angemeldet seh aber kein guthaben ({n_amount})\n",
        ],
        "reply": [
            "{agent}: Was steht unter dem Rubbelfeld?\n{first}: {gift_code}\n{agent}: Und die Ziffern daneben?\n"
            "{first}: {pin}\n",
            "{agent}: Unter welchem Benutzerkonto haben Sie bestellt?\n{first}: {username}, Bestellung {n_ticket}\n",
            "{agent}: Bitte nennen Sie die Prüfziffer auf der Rückseite.\n{first}: {cvv}\n",
        ],
        "list": ["Zusammenfassung:\n• Code: „{gift_code}“\n• Bestätigungscode: {otp}\n• Artikel {n_sku}\n"],
        "inline": ["Der Code lautet\n{gift_split}\n(aus dem PDF abgetippt)\n"],
    },
    "fr": {
        "sms": [
            "sms de {first_lc} : le bon {gift_code} est refusé, erreur {n_error}. code {pin}\n",
            "mon pseudo c'est {handle}, je n'arrive plus à me connecter depuis la {n_version}\n",
        ],
        "reply": [
            "{agent} : Que voyez-vous sous la zone à gratter ?\n{first} : {gift_lc}\n{agent} : Et les chiffres à "
            "côté ?\n{first} : {pin_spaced}\n",
            "{agent} : Pouvez-vous me donner le code reçu par SMS ?\n{first} : {otp}\n",
            "{agent} : Avec quel compte êtes-vous connecté ?\n{first} : « {username} »\n",
        ],
        "list": ["Récap :\n- carte cadeau {gift_spaced}\n- cryptogramme {cvv}\n- montant {n_amount}\n"],
        "inline": ["Le code (copié du mail du {n_date}) : `{gift_code}`\n"],
    },
    "es": {
        "sms": [
            "sms de {first_lc}: el cupón {gift_lc} no entra, sale {n_error}. pin {pin}\n",
            "mi usuario es {handle} y no me sale el saldo de {n_amount}\n",
        ],
        "reply": [
            "{agent}: ¿Qué pone debajo de la banda para rascar?\n{first}: {gift_code}\n{agent}: ¿Y los números de "
            "al lado?\n{first}: {pin}\n",
            "{agent}: ¿Me dices el código que te llegó por SMS?\n{first}: {otp}\n",
            "{agent}: ¿Con qué cuenta entraste?\n{first}: {username}\n",
        ],
        "list": ['Resumen:\n1. código: "{gift_code}"\n2. CVV: {cvv}\n3. referencia {n_ticket}\n'],
        "inline": ["El código es este:\n{gift_split}\nlo copié del correo del {n_date}\n"],
    },
    "nl": {
        "sms": [
            "sms van {first_lc}: code {gift_lc} doet het niet, foutmelding {n_error}. pincode {pin}\n",
            "mijn gebruikersnaam is {handle}, inloggen lukt niet meer sinds {n_version}\n",
        ],
        "reply": [
            "{agent}: Wat staat er onder de kraslaag?\n{first}: {gift_code}\n{agent}: En de cijfers ernaast?\n"
            "{first}: {pin_spaced}\n",
            "{agent}: Welke code kreeg je per sms?\n{first}: {otp}\n",
            "{agent}: Met welk account ben je ingelogd?\n{first}: '{username}'\n",
        ],
        "list": ["Overzicht:\n- cadeaukaart {gift_spaced}\n- beveiligingscode {cvv}\n- bedrag {n_amount}\n"],
        "inline": ["De code (uit de mail van {n_date}): `{gift_code}`\n"],
    },
    "pl": {
        "sms": [
            "sms od {first_lc}: kod {gift_lc} nie przechodzi, błąd {n_error}. pin {pin}\n",
            "mój login to {handle}, nie mogę się zalogować od wersji {n_version}\n",
        ],
        "reply": [
            "{agent}: Co jest pod polem do zdrapania?\n{first}: {gift_code}\n{agent}: A cyfry obok?\n"
            "{first}: {pin_spaced}\n",
            "{agent}: Jaki kod przyszedł SMS-em?\n{first}: {otp}\n",
            "{agent}: Na jakie konto się logujesz?\n{first}: {username}\n",
        ],
        "list": ["Podsumowanie:\n- bon {gift_spaced}\n- kod CVV {cvv}\n- kwota {n_amount}\n"],
        "inline": ["Kod wygląda tak:\n{gift_split}\n(przepisany z maila z {n_date})\n"],
    },
    # Written by tools and agents, in English whatever the customer's language.
    "shared": {
        "header": [
            "Ticket {n_ticket} - via SMS - {n_date}\n",
            "merged from web widget, case {n_ticket}\n",
            "== imported from old helpdesk {n_time} ==\n",
        ],
        "dump": [
            "Web form submission\n  Full name ........ {full}\n  Account ID ....... {username}\n  Voucher .......... "
            "{gift_code}\n  Security PIN ..... {pin}\n  Error shown ...... {n_error}\n",
            "POST /support?user_handle={handle}&voucher={gift_code}&pin={pin}&sku={n_sku}\n",
            "export.csv\nticket,login,code,pin,amount\n{n_ticket},{username},{gift_code},{pin},{n_amount}\n",
            "ticket;customer;voucher;status\n{n_ticket};{full};{gift_lc};{n_error}\n",
            "tool redeem_voucher code='{gift_code}' pin='{pin}' -> {n_error}\n",
            "account:\n  handle: {handle}\nvoucher:\n  code: {gift_code}\n  pin: {pin}\n  sku: {n_sku}\n",
        ],
    },
}


def compose_fresh(rng: random.Random, family: Family, lang: str) -> list[str]:
    parts, shared = family[lang], family["shared"]
    out = [rng.choice(shared["header"])]
    for kind in rng.sample(["sms", "reply", "list", "inline"], rng.randint(2, 3)):
        out.append(rng.choice(parts[kind]) + "\n")
    if rng.random() < 0.5:
        out.append(rng.choice(shared["dump"]))
    return out
