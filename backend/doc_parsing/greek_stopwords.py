"""Greek stopwords for BM25.

`bm25s` ships stopword lists for thirteen languages and Greek is not one of
them, so passing `language="greek"` raises. It does accept a sequence
instead of a language code (the type hint says `str`; the implementation
falls through to `return stopwords` for anything non-string), which is what
this list is for.

Worth having rather than skipping: without it, "πότε είναι η εξέταση του
μαθήματος" contributes "του", "η" and "είναι" as query terms, and those
appear in nearly every one of the 1000 nodes. They add noise to the ranking
and dilute the one term that actually discriminates.
"""

GREEK_STOPWORDS: tuple[str, ...] = (
    # articles
    "ο", "η", "το", "οι", "τα", "του", "της", "των", "τον", "την", "τους", "τις",
    "ενα", "ένα", "μια", "μία", "ενας", "ένας", "ενος", "ενός",
    # pronouns
    "εγω", "εγώ", "εσυ", "εσύ", "αυτος", "αυτός", "αυτη", "αυτή", "αυτο", "αυτό",
    "εμεις", "εμείς", "εσεις", "εσείς", "αυτοι", "αυτοί", "αυτες", "αυτές", "αυτα", "αυτά",
    "μου", "σου", "μας", "σας", "τι", "ποιος", "ποια", "ποιο", "που", "πού",
    # prepositions / conjunctions / particles
    "και", "κι", "ή", "η", "αλλα", "αλλά", "ομως", "όμως", "οτι", "ότι", "αν", "εαν", "εάν",
    "σε", "στο", "στη", "στην", "στον", "στους", "στις", "στα", "απο", "από",
    "με", "για", "προς", "παρα", "παρά", "κατα", "κατά", "μετα", "μετά", "χωρις", "χωρίς",
    "ως", "οπως", "όπως", "ωστε", "ώστε", "ενω", "ενώ", "καθως", "καθώς",
    # copula / very common verbs
    "ειναι", "είναι", "ημουν", "ήμουν", "ηταν", "ήταν", "εχει", "έχει", "εχω", "έχω",
    "εχουν", "έχουν", "θα", "να", "δεν", "μη", "μην",
    # misc high-frequency
    "πολυ", "πολύ", "καθε", "κάθε", "ολα", "όλα", "ολοι", "όλοι", "αλλο", "άλλο",
    "τωρα", "τώρα", "ετσι", "έτσι", "εδω", "εδώ", "εκει", "εκεί",
)