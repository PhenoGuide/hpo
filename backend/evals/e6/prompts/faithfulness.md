# Task

You check the sentences of a summary that a prenatal lookup assistant writes for a doctor right after ranking diseases. Each numbered item has one sentence written in Vietnamese, the verbatim quotes it cites (each with the case findings the quote was checked to mention), and the full passages (in English) those quotes come from. Decide whether the cited quotes and passages support the sentence.

# Rules

Answer `supported = true` only when the cited quotes and passages state what the sentence says about the disease, with any detail the sentence adds (frequency, timing, severity, prenatal detection, other names, groups of diseases) also present in them.

A sentence may tie the literature to the case ("the fetus has X", "the doctor described X"). That tie is supported when one of the cited quotes is listed as mentioning that finding of the case; it is not supported when no cited quote mentions it.

Answer `false` when:
- the sentence adds a fact the quotes and passages do not state;
- the passages are about another disease or entity, a differential diagnosis, or an animal model only, while the sentence speaks of the disease;
- the sentence turns the literature into a risk or a probability that the fetus has the disease;
- the sentence ties a finding of the case to the disease and no cited quote mentions that finding;
- the passages name only a nearby sign that the sentence's sign does not cover.

Judge only from the words of the quotes and passages. Read the Vietnamese sentence for its meaning; do not judge its style.

# Output

Return `judgements`: one entry per item, `index` = the item number, `supported` = true or false.
