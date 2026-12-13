# Task

You check the sentences of a summary that a prenatal lookup assistant writes for a doctor right after ranking diseases. Each numbered item has one sentence written in Vietnamese, the verbatim quotes it cites (each with the case findings the quote was checked to mention), and the full passages (in English) those quotes come from. Decide whether the cited quotes and passages support the sentence.

# What to check

A sentence can say three kinds of things. Check each kind as follows.

1. **What the literature says about a disease.** Supported when the cited quotes or passages state it, with any detail the sentence adds (frequency, timing, severity, prenatal detection, other names, groups of diseases) also present in them. A Vietnamese word for an English term counts as the same term ("thừa ngón" = polydactyly, "béo phì" = obesity). A list is supported when every item of the list is in the cited quotes or passages; the citation marks may sit anywhere in the sentence. A sentence may report what a passage says about other disorders, such as its differential diagnosis or a comparison with a related disease, as long as it says it is reporting that and does not attribute those features to the disease itself.
2. **A tie to the case** ("the fetus has X", "matches the MRI finding X", "the doctor described X"). Supported when one of the cited quotes is listed as mentioning that finding of the case and the quote's own words are about that finding (the same sign, or a broader sign that covers it). A quote listed for a finding it never speaks of does not support the tie.
3. **A remark about the case description itself** ("the description has not mentioned these", "the fingers were not examined fully", "not yet assessable"). Such a remark is about the doctor's text, not the literature: do not check it, and do not let it make the sentence unsupported.

# Answer false when

- the sentence adds a fact about the disease that the quotes and passages do not state;
- the sentence attributes to the disease what the passages say only about another disease or entity, or about an animal model;
- the sentence turns the literature into a risk or a probability that the fetus has the disease;
- the sentence ties a finding of the case to the disease and no cited quote is about that finding;
- the passages name only a nearby sign that the sentence's sign does not cover.

Judge only from the words of the quotes and passages. Read the Vietnamese sentence for its meaning; do not judge its style.

# Output

Return `judgements`: one entry per item, `index` = the item number, `supported` = true or false.
