"""Single source of truth for the Hinglish vocabulary and CMD measurement
(audit R1/R3). analyze, transforms and llm all import from this module, so the
historically divergent word lists (analyze's HINGLISH_WORDS, transforms'
substitution map, llm's private mock pairs) can never drift apart again.

Dependency direction: vocab owns the data and imports nothing from the app —
transforms/analyze/llm import vocab (llm lazily, inside _mock_codemix), so no
import cycle is possible (transforms imports llm).

Two-level CMD semantics (audit R3 — deliberate, documented here):
- analyze.register_profile reports a corpus-level CMI index over the seed
  corpus, CMI = 100 * (Hi + Hm/2) / (Hi + Hm + En) (RESEARCH §2.2), and derives
  the project's default_cmd from it. That profile classifies tokens against the
  canonical HINGLISH_WORDS list below.
- measure_cmd reports a per-utterance 0–1 Hindi-token share — the per-case
  verification yardstick the transform chain checks its CMD target against
  (§5.5). Its default vocabulary is CMD_VOCAB: the canonical list PLUS every
  token the substitution/phrase layer can itself produce, so freshly mixed
  output is counted as Hindi even when the word is not (yet) in the core list.
Both levels classify tokens against THIS module's lists, so they cannot drift.
"""

# NOTE we need similar for multiple languages
import re

DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")

_TOKEN_RE = re.compile(r"[a-z\u0900-\u097F']+")

# Transliterated-Hinglish vocabulary (L3Cube HinglishNLP-style): common Hindi
# pronouns, question words, verbs, function words and support-chat staples in
# Roman script. Deliberately EXCLUDES English loanwords used in India ("order",
# "refund", "return", "delivery") and English-identical tokens ("the", "do",
# "me", "is", "us", "or", "are", "to") — those must count as English for CMI.
HINGLISH_WORDS = set((  # noqa: SIM905 — prose-style word bank on purpose: the
    # literal is written as readable, sectioned lines and split once at the end;
    # a list literal of ~500 quoted words would be far less maintainable.
    # pronouns & determiners
    "main mai mein hum tum tu aap wo woh vo ye yeh "
    "ise isko isne isse usko usne usse inko unko unhone inse unse iska iski uska uski inka unka isme usme "
    "mujhe mujhko mujhse tujhe tujhko tujhse humko humein hamein hame humse aapko aapse aapne aapka aapki aapke "
    "tumko tumse tumne tumhara tumhari tumhare mera meri mere meraa tera teri tere apna apni apne khud khudka "
    "wahi yahi wahin yahin sab sabhi sabko sabki sabka sabse koi kisi kuch kuchbhi dono teeno "
    "itna itne itni utna utne utni jitna jitne jitni wala wali wale hamara hamari hamare "
    # question words
    "kya kyaa kyun kyu kyon kiu kese kab kabse kaha kahan kahaan kaise kaisa kaisi kitna kitne kitni "
    "kidhar idhar udhar kyunki kabhi "
    # copulas, auxiliaries, negation, particles
    "hai hain ho hu hun hoon tha thi hota hoti hote hokar hoke hua hue hui huva hoga hogi honge hogya hogaya hogai hogayi "
    "raha rahi rahe rha rhi rehna rehta rehti rehte "
    "nahi nahin nhi nai ni na mat bilkul bhi bhee hi hee toh tho bas sirf "
    "haan han haanji hnn hn ji arre arey "
    # function words / postpositions
    "ka ke ki ko se mein pe par tak bina sath saath liye jaisa jaisi jaise aisa aisi aise waisa waisi waise "
    "aur ya agar magar lekin jab jabse tab tabhi phir fir phirse firse dobara dubara abhi ab badme isliye "
    # adverbs & quantifiers
    "bahut bohot bohat bhot kaafi kafi zyada jyada kam thoda thora poora pura puri adhoora adhura aadha adhi "
    "ekdum ekdam har turant jaldi dheere der deri thik theek "
    "yahan wahan yaha waha upar neeche niche andar bahar saamne samne peeche pichhe aage beech alag pehle baad wapas "
    # karna family
    "kar kr karo krdo kardo karna krna karti karta karte karu karun kare karen karein karega karegi karenge "
    "karunga karungi karke krke kara kari kiya ki kiye karlo karle karli karliya kardiya kardi krdiya kariye kariyega "
    # sakna / chahna / compulsion
    "sakta sakti sakte sake chahiye chaiye chahye chahta chahti chahte chaha chahna padega padegi padenge "
    # jaana / aana
    "ja jaa jana jao jayega jayegi jayenge jaunga jaungi gaya gayi gaye gya jata jaata jati jaati jate "
    "aa aana aao aata aati aate aayega aayegi aayenge aaya aayi aaye aya "
    # dena / lena
    "de dena denge dunga dungi diya di diye dijiye dedo deta deti dete "
    "le lena lenge lunga liya li liye leta leti lete lelo lele leliya leli "
    # milna / bolna
    "mil mila mile mili milna milta milti milte milega milegi milenge milgya milgaya milke "
    "bol bola boli bole bolna bolta bolti bolte bolo bolenge bolunga boliye "
    # dekhna / sunna / batana
    "dekh dekho dekha dekhi dekhna dekhta dekhti dekhte dekhlo dekhle dekhiye "
    "sun suno suna suni sune sunna sunta sunti sunte sunlo sunle suniye "
    "bata batao batana batata batati batate bataya bataye batado bataiye "
    # samajhna / poochna / dikhana
    "samajh samjha samjho samjhi samjhe samajhna samajhta samajhti "
    "puch pooch puchna poochna pucha poocha puche puchta puchti puchho "
    "dikh dikha dikhaao dikhta dikhti dikhe dikhi "
    # bhejna / maangna / kharidna / bechna
    "bhej bhejo bheja bhejna bhejta bhejti bhejte bhejdo "
    "mang manga mangna maang maanga maangna mangta mangti mangte maango "
    "kharid kharida kharidna kharido bech bechna becho becha "
    # everyday verbs
    "kha khana khaana khao khaya khai khaye khatam pi piya piyo peena "
    "sona sota soti soya soyi sone uth utha utho uthna uthta uthti "
    "baith baitho baithna baitha baithi baithe chal chalo chalna chalta chalti chalte chale chalega chalao chalu "
    "ruk ruko rukna ruka ruki ruke padh padho padha padhi padhna padhta padhti padhte padhlo "
    "likh likho likha likhi likhna likhta likhti likhte likhdo rakh rakho rakha rakhna rakhdo "
    "bana banao banaya banaye banana banta banti bante banega banegi banke "
    "todo toda todna khol kholo khola kholna bhool bhulo bhoolna bhul bhulna "
    "soch socho socha sochi sochte sochna lag laga lagi lage lagta lagti lagte lagna "
    "dhundh dhundo dhundha dhundhna dhoondho dhoondh la lao laana lana laya layi laye bhar bharo bhara bharna "
    "hona bandh band shuru yaad yad "
    # adjectives
    "accha achha acha acchi achhi achi achhe achche acche bura buri bure bekar bekaraar badiya badhiya kharab "
    "sahi galat ghalat naya nayi naye purana purani purane bada badi bade chota choti chhota chhoti chhote "
    "lamba lambi aasan asaan aasaan mushkil mehnga mehngi sasta sasti tez "
    # people, honorifics, chat fillers
    "bhai bhaiya bhaiyya behen didi bhabhi maa papa ammi abbu biwi janab sahab banda baccha bacche aadmi admi dost "
    "yaar yaarr namaste namaskar shukriya dhanyavad dhanyawad kripya maaf matlab matlb maalum malum pata pta "
    "baat baath cheez wajah haal "
    # support-chat nouns
    "paisa paise rupya rupaya rupaye hisab khata baki baaki dikkat dikat hal jawab javab jwab madad maddad "
    "galti gadbad jhol pareshan tang thak barabar "
    # numbers & time
    "teen chaar paanch saat aath nau das bees aaj kal parso subah shaam raat dopahar din hafte mahina mahine "
    "saal ghanta ghante waqt samay"
).split())

# Large English→Hinglish substitution map for the offline code-mixing fallback
# (RESEARCH §2.2: CodeMixBench v2 word-substitution recipe). Values are single
# romanized tokens; everyday vocabulary only — domain terms (order, refund,
# delivery…) stay English, as real Hinglish support chats do, and are mangled
# later by the transform chain's op 5.
HINGLISH_SUBS = {
    # question words / agreement
    "what": "kya", "why": "kyun", "how": "kaise", "when": "kab", "where": "kahan",
    "who": "kaun", "whom": "kisko", "whose": "kiska", "which": "kaunsa",
    "yes": "haan", "yeah": "haan", "yep": "haan", "yup": "haan",
    "no": "nahi", "nope": "nahi", "not": "nahi", "okay": "thik", "ok": "thik",
    "either": "koi",
    # pronouns / determiners
    "i": "mai", "im": "mai", "me": "mujhe", "my": "mera", "mine": "mera", "myself": "khud",
    "we": "hum", "us": "humein", "our": "hamara", "ours": "hamara",
    "you": "aap", "your": "aapka", "yours": "aapka", "yourself": "khud",
    "he": "wo", "she": "wo", "him": "usko", "his": "uska", "her": "usko", "hers": "uska",
    "it": "ye", "its": "iska", "they": "wo", "them": "unko", "their": "unka",
    "this": "ye", "these": "ye", "that": "wo", "those": "wo",
    "here": "yahan", "there": "wahan",
    "everyone": "sab", "everybody": "sab", "someone": "koi", "somebody": "koi",
    "anyone": "koi", "anybody": "koi", "something": "kuch", "anything": "kuch",
    "all": "sab", "both": "dono", "few": "kuch", "several": "kai", "many": "kai",
    "each": "har", "every": "har", "other": "doosra", "others": "doosre",
    "another": "doosra", "same": "wahi", "such": "aisa", "own": "apna",
    # degree / quantity
    "very": "bahut", "really": "sachme", "too": "bhi", "also": "bhi", "only": "sirf",
    "just": "bas", "more": "zyada", "less": "kam", "little": "thoda", "lot": "bahut",
    "enough": "kaafi", "plenty": "kaafi", "half": "aadha", "single": "ek",
    "multiple": "kai", "some": "kuch", "any": "koi",
    "completely": "bilkul", "totally": "bilkul", "absolutely": "bilkul", "quite": "kaafi",
    # time
    "now": "ab", "today": "aaj", "tomorrow": "kal", "yesterday": "kal", "then": "phir",
    "soon": "jaldi", "later": "baadme", "early": "pehle", "again": "dobara",
    "always": "hamesha", "sometimes": "kabhi", "often": "aksar", "daily": "roz",
    "morning": "subah", "afternoon": "dopahar", "evening": "shaam", "night": "raat",
    "day": "din", "week": "hafta", "month": "mahina", "year": "saal", "hour": "ghanta",
    "immediately": "turant", "instantly": "turant", "back": "wapas",
    # place / direction
    "inside": "andar", "outside": "bahar", "above": "upar", "below": "neeche",
    "under": "neeche", "over": "upar", "near": "paas", "far": "door",
    "behind": "peeche", "ahead": "aage", "forward": "aage",
    "somewhere": "kahin", "anywhere": "kahin",
    # connectors
    "and": "aur", "or": "ya", "but": "lekin", "because": "kyunki", "so": "toh",
    "though": "halaanki", "although": "halaanki", "however": "lekin", "plus": "aur",
    "if": "agar", "else": "warna", "therefore": "isliye",
    # modality / certainty
    "maybe": "shayad", "perhaps": "shayad", "definitely": "pakka", "surely": "pakka",
    "certainly": "zaroor", "unfortunately": "afsoos", "together": "saath",
    # verbs
    "do": "karo", "done": "hogaya", "make": "banao", "made": "banaya", "create": "banao",
    "go": "jao", "gone": "gaya", "went": "gaya", "come": "aao", "came": "aaya",
    "see": "dekho", "saw": "dekha", "seen": "dekha", "look": "dekho", "looked": "dekha",
    "watch": "dekho", "show": "dikha", "listen": "suno", "hear": "suno", "heard": "suna",
    "say": "bolo", "said": "bola", "speak": "bolo", "spoke": "bola",
    "tell": "batao", "told": "bataya", "ask": "poochho", "asked": "poochha",
    "write": "likho", "wrote": "likha", "read": "padho", "send": "bhejo", "sent": "bheja",
    "give": "dedo", "gave": "diya", "take": "lelo", "took": "leliya", "bring": "lao",
    "buy": "kharido", "bought": "kharida", "sell": "becho", "sold": "becha",
    "keep": "rakho", "kept": "rakha", "put": "rakho", "hold": "pakdo", "stop": "ruko",
    "open": "kholo", "work": "kaam", "help": "madad", "change": "badlo", "changed": "badla",
    "find": "dhundo", "found": "mila", "search": "dhundo", "got": "mila", "lost": "khoya",
    "forgot": "bhulgaya", "understand": "samjha", "understood": "samjha",
    "explain": "samjhao", "eat": "khao", "drink": "piyo", "sit": "baitho", "meet": "milo",
    "handle": "sambhalo", "save": "bachao",
    # adjectives
    "good": "accha", "nice": "accha", "great": "badhiya", "fine": "thik", "well": "thik",
    "bad": "kharab", "terrible": "ghatiya", "awful": "ghatiya", "horrible": "ghatiya",
    "amazing": "zabardast", "awesome": "zabardast", "wonderful": "zabardast",
    "excellent": "badhiya", "right": "sahi", "correct": "sahi", "wrong": "galat",
    "incorrect": "galat", "false": "galat", "true": "sach", "real": "asli",
    "genuine": "asli", "fake": "nakli", "big": "bada", "large": "bada", "huge": "bada",
    "small": "chhota", "tiny": "chhota", "long": "lamba", "short": "chhota",
    "tall": "lamba", "high": "uncha", "low": "neecha", "heavy": "bhaari", "light": "halka",
    "new": "naya", "old": "purana", "fresh": "taaza", "stale": "baasi", "young": "jawan",
    "strong": "mazboot", "weak": "kamzor", "easy": "aasan", "simple": "aasan",
    "hard": "mushkil", "difficult": "mushkil", "tough": "mushkil", "important": "zaroori",
    "necessary": "zaroori", "possible": "sambhav", "impossible": "namumkin",
    "ready": "taiyar", "free": "muft", "cheap": "sasta", "expensive": "mehnga",
    "costly": "mehnga", "rich": "amir", "happy": "khush", "glad": "khush", "sad": "dukhi",
    "angry": "naraaz", "upset": "naraaz", "annoyed": "naraaz", "tired": "thaka",
    "hungry": "bhookha", "thirsty": "pyaasa", "hot": "garam", "warm": "garam",
    "cold": "thanda", "sweet": "meetha", "clean": "saaf", "dirty": "ganda",
    "beautiful": "sundar", "pretty": "sundar", "safe": "surakshit",
    "dangerous": "khatarnak", "risky": "khatarnak", "special": "khaas",
    "strange": "ajeeb", "weird": "ajeeb", "broken": "kharab", "full": "poora",
    "empty": "khali", "closed": "band", "fast": "jaldi", "quick": "jaldi",
    "slow": "dheere", "slowly": "dheere", "better": "behtar",
    # nouns — everyday vocabulary (domain terms intentionally stay English)
    "problem": "dikkat", "problems": "dikkat", "issue": "dikkat", "issues": "dikkat",
    "trouble": "museebat", "difficulty": "mushkil", "matter": "baat", "thing": "cheez",
    "things": "cheezein", "stuff": "cheez", "job": "kaam", "task": "kaam",
    "money": "paisa", "cash": "paisa", "rupee": "rupya", "rupees": "rupye",
    "price": "daam", "cost": "daam", "bill": "billa", "shop": "dukan", "store": "dukan",
    "market": "bazaar", "house": "ghar", "home": "ghar", "door": "darwaza",
    "window": "khidki", "street": "gali", "road": "sadak", "city": "sheher",
    "town": "sheher", "village": "gaon", "country": "desh", "world": "duniya",
    "water": "paani", "food": "khana", "meal": "khana", "tea": "chai", "milk": "doodh",
    "book": "kitaab", "word": "shabd", "name": "naam", "friend": "yaar", "bro": "bhai",
    "brother": "bhai", "sister": "behen", "people": "log", "person": "aadmi",
    "man": "aadmi", "woman": "aurat", "boy": "ladka", "girl": "ladki",
    "child": "bachcha", "children": "bachche", "kid": "bachcha", "guy": "banda",
    "guys": "yaar", "mind": "dimaag", "brain": "dimaag", "life": "zindagi",
    "love": "pyaar", "hate": "nafrat", "anger": "gussa", "reason": "wajah",
    "cause": "wajah", "question": "sawaal", "answer": "jawab", "mistake": "galti",
    "error": "galti", "fault": "galti", "delay": "deri", "luck": "kismat",
    "truth": "sach", "lie": "jhoot", "sound": "awaaz", "voice": "awaaz", "noise": "shor",
    "color": "rang", "colour": "rang", "complaint": "shikayat", "complain": "shikayat",
    "damage": "nuksaan", "loss": "nuksaan", "profit": "faayda", "benefit": "faayda",
    "worry": "chinta", "hurry": "jaldi", "clothes": "kapde", "cloth": "kapda",
    "vehicle": "gaadi", "car": "gaadi", "weather": "mausam", "rain": "baarish",
    "address": "pata",
}

# Count-preserving phrase swaps applied before word substitution (they fix the
# worst word-level collisions, e.g. "how much" → "kitna", not "kaise zyada").
HINGLISH_PHRASES = {
    "what is": "kya hai", "what happened": "kya hua", "how much": "kitna",
    "how many": "kitne", "i want": "mujhe chahiye", "i need": "mujhe chahiye",
    "thank you": "shukriya", "of course": "bilkul", "please help": "madad karo",
}

# CMD measurement vocabulary (RESEARCH §2.2): the canonical word list plus
# everything the substitution/phrase layer can itself produce, so substituted
# output is counted as Hindi during per-case verification.
CMD_VOCAB = HINGLISH_WORDS | set(HINGLISH_SUBS.values()) | {
    w for v in HINGLISH_PHRASES.values() for w in v.split()
}


def measure_cmd(text: str, vocab: set[str] | None = None) -> float:
    """Per-utterance CMD measurement (RESEARCH §2.2 verification step): share
    of tokens that are Devanagari or known transliterated Hinglish, in 0–1.

    This is the per-case yardstick behind transforms' code-mix verification;
    analyze.register_profile's corpus-level CMI index is a different (documented)
    statistic — see the module docstring. `vocab` defaults to CMD_VOCAB; pass a
    narrower set to measure against a specific word list only.
    """
    vocab = CMD_VOCAB if vocab is None else vocab
    toks = _TOKEN_RE.findall(text.lower())
    if not toks:
        return 0.0
    hi = sum(1 for w in toks if DEVANAGARI_RE.search(w) or w in vocab)
    return round(hi / len(toks), 3)
