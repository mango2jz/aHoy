# The known/unknown framework: primary-source check

**Date:** 2026-11-27 · **Status:** research note. It does not change SPEC.md.

**Purpose.** aHoy's new scope adds a "known knowns" confirmation step before the overview (root) node, and uses the known/unknown matrix to move items from unknown to known. A secondary report (a Google Doc) proposed the framework. This note checks its key claims against primary sources, adds the self-assessment research the doc left out, and turns the findings into design implications that are clearly labelled as inference. Wherever a primary source could not be reached, the note says so. Bracketed tags such as [Wason 1960] refer to the Sources list at the end.

---

## 1. Verdict table

| # | Claim | Doc says | Primary source says | Status | Citation |
|---|---|---|---|---|---|
| 1 | DoD briefing | Rumsfeld named known knowns, known unknowns and unknown unknowns on 12 Feb 2002 | The transcript (11:31 a.m. EST, answering a question about Iraq and terrorists) names exactly those three. There is no fourth category. | Confirmed | [DoD 2002] |
| 2 | Origin of the phrase | Rumsfeld first heard it from William Graham in the late 1990s | The memoir's author's note credits William R. Graham, his colleague on the late-1990s Ballistic Missile Threat Commission | Confirmed (author's own site; book not opened) | [Rumsfeld 2011] |
| 3 | Older lineage | Socrates, Aquinas, al-Ghazali, Bunker 1968, NASA "unk-unks" | No primary source checked | UNVERIFIED | none |
| 4 | Johari window | Luft & Ingham 1955; its four panes map onto the epistemic quadrants | The citation is consistent across sources (Proc. Western Training Lab in Group Development, UCLA), but the 1955 text could not be reached. Johari's axes are "known to self / known to others" about one's own *traits*. They do not describe awareness of one's own ignorance, so the mapping is only an analogy | Citation confirmed (secondary); mapping weak | [Luft & Ingham 1955] |
| 5 | Polanyi | "Polanyi (1958): we know more than we can tell" | The line is "we can know more than we can tell", on p. 4 of *The Tacit Dimension* (1966, Terry Lectures). The 1958 book is *Personal Knowledge*. Every source located agrees, but the book itself was not opened | Corrected (year and wording) | [Polanyi 1966] |
| 6 | Unknown knowns | Žižek (2006) and Daase & Kessler (2007) defined them as "what we do not like to know" | "What we do not like to know" is Daase & Kessler's own phrase, the fourth item of their list (know / do not know / cannot know / do not like to know). Žižek's 2004 essay defines unknown knowns as things we don't know that we know: disavowed beliefs and practices. Its wording was seen only in reposts. His 2006 *Topoi* paper is confirmed | Corrected (attribution split) | [Daase & Kessler 2007; Žižek 2004; Žižek 2006] |
| 7 | Cynefin | Created at IBM in 1999; the doc's table uses the domain "Clear" | Snowden & Boone (HBR, Nov 2007) call that domain **Simple**. "Clear" is a later relabel (secondary sources). The first peer-reviewed statement is Kurtz & Snowden 2003. The 1999 date rests only on secondary sources | Corrected (label); 1999 date unverified | [Snowden & Boone 2007; Kurtz & Snowden 2003] |
| 8 | IOED sample | "16 Yale undergraduates" | Study 1 had **16 Yale graduate students**. Study 2 used undergraduates. The paper has 12 studies. The illusion is "far stronger for explanatory knowledge" than for facts, procedures or narratives. The doc's citation #26 is actually a 2011 CogSci proceedings paper (Silk-Eglit & Kurtz), not Rozenblit & Keil | Corrected | [Rozenblit & Keil 2002] |
| 9 | Reasons vs explanation | Giving reasons "hardens convictions"; causal explanation moderates them | Mechanistic explanation lowered rated understanding and moderated attitudes (Exps 1–2). Listing reasons did **not** produce these effects (Exp 2). The abstract reports no effect for reasons, not hardening | Corrected | [Fernbach et al. 2013] |
| 10 | Wason 2-4-6 | 6 of 29 correct first; 13 one wrong rule; 9 two or more; 1 none | Exactly as the abstract states | Confirmed | [Wason 1960] |
| 11 | Wason follow-up | "23 of 29 eventually solved by the fifth trial" (via Klein) | Not in the abstract. The results table could not be read from the scan | UNVERIFIED | [Wason 1960] |
| 12 | Klayman & Ha | A positive-test strategy is often efficient and fails when the true rule is broader | Consistent with the paper (Psych Rev 94:211–228) | Confirmed | [Klayman & Ha 1987] |
| 13 | Hart et al. meta-analysis | 91 studies, ~8,000 participants; d = 0.36, 0.51 (value-relevant), 0.69 (closed-minded), −0.39 (uncongenial information more useful) | All four values are in Tables (k = 300 groups). The 0.69 rests on only 6 cases and the −0.39 on 11 | Confirmed (thin subgroups) | [Hart et al. 2009] |
| 14 | Einstellung, about 3 SD | Experts drop about 3 SD (~600 Elo), shown by eye tracking at 50 Hz | The 3 SD figure is from *Cognitive Psychology* 56:73–102. The eye-tracking mechanism is a separate paper (*Cognition* 108:652–661). "600 Elo", "50 Hz" and "doubled solution times" were not found | 3 SD confirmed; the other details UNVERIFIED | [Bilalić et al. 2008a; 2008b] |
| 15 | Sheridan & Reingold | 8 of 17 in both groups chose the Einstellung move | Confirmed (PLoS ONE). Experts escaped when the familiar move was a blunder | Confirmed | [Sheridan & Reingold 2013] |
| 16 | Graber et al. | 100 cases; 74% cognitive, 65% system; 46% both; 5.9 factors per case; premature closure the commonest | All confirmed. Caveat: the cases came from quality assurance (57), voluntary reports (33) and autopsy (10) at 5 academic centres, so this is not a rate sample | Confirmed | [Graber et al. 2005] |
| 17 | Singh et al. | About 5% of US adults, ~12 million a year, about half potentially harmful | 5.08%, about 12 million, about half potentially harmful | Confirmed | [Singh et al. 2014] |
| 18 | Premortem "30%" | Klein says prospective hindsight raises correct identification of reasons by 30%; the doc's caveat says the study measured "30% more reasons", not accuracy | Klein's sentence is confirmed through reprints (the HBR page is paywalled). The 1989 abstract says **temporal perspective showed little influence**. *Outcome certainty* made explanations longer and more episodic, and no accuracy measure is reported. The source of "30%" is not in the abstract | Klein quote confirmed; the 30% effect is weak or unsupported | [Klein 2007; Mitchell et al. 1989] |
| 19 | Curriculum story | Team estimated 18–30 months; about 40% of similar teams never finished; none finished in under 7–10 years | Kahneman's own accounts give 1.5–2.5 years, ~40% never finished and 7–10 years (the book took about 8). It is one expert's recollection, not data | Confirmed (anecdote) | [Kahneman 2011; Kahneman & Lovallo 1993] |
| 20 | Flyvbjerg & Budzier | 1,471 IT projects; mean overrun 27%; 1 in 6 a "Black Swan" with a 200% cost overrun and almost 70% schedule overrun | Exactly as the abstract states | Confirmed | [Flyvbjerg & Budzier 2011] |
| 21 | Reference-class use | "Not one of several hundred transport forecasts used RCF" | Not found | UNVERIFIED | none |
| 22 | Key Assumptions Check | 1–2 hours at project start; DC sniper; 70,000+ white vans | "An hour or two" with a four-step method. The DC sniper example and the "more than 70,000" vans are in the primer. The primer offers no effectiveness data | Confirmed | [CIA 2009] |
| 23 | ACH | Developed at the CIA 1978–1986; scoring inconsistency counters confirmation bias | The 8-step method is in Heuer ch. 8 (step 5: "trying to disprove the hypotheses"). The 1978–86 dating was not verified. Experimental tests with analysts did not show ACH improving judgement, and found less use of base rates | Method confirmed; efficacy weak | [Heuer 1999; Dhami et al. 2019] |
| 24 | Diagnostic checklists | Three checklist types plus a time-out | Three types confirmed. The authors say the checklists "were developed informally and have not been subjected to rigorous evaluation" | Confirmed (the doc omits this caveat) | [Ely et al. 2011] |
| 25 | C-K theory | K holds propositions with logical status; C holds "undecidable" ones; four operators | K is the propositions that have a logical status for designer D. A concept is a proposition with **no logical status in K**. The paper notes that "undecidable" can itself be a logical status. Four operators confirmed | Confirmed (minor nuance) | [Hatchuel & Weil 2003; 2009] |
| 26 | Co-evolution | Expert designers co-evolve problem and solution | Protocol study of nine experienced industrial designers, *Design Studies* 22(5) | Confirmed | [Dorst & Cross 2001] |
| 27 | Value of information | Information has value only if it can change the decision | This is the standard decision-theoretic result (information value theory). Citation confirmed; the text was not read | Confirmed (theory) | [Howard 1966] |
| 28 | Baconian approach | Feduzi & Runde 2014; "Feduzi et al. 2018" in AMR; counterfactual reasoning beats disconfirmation | 2014 OBHDP confirmed. The AMR paper is **2022**, 47(3):402–424; 2018 was the AOM proceedings version. The superiority claim is a *theoretical* argument | Corrected (year); claim theoretical | [Feduzi & Runde 2014; Feduzi et al. 2022] |
| 29 | Psychological safety | 51 teams; team efficacy not linked to learning once psychological safety is controlled | Exactly as the abstract states | Confirmed | [Edmondson 1999] |
| 30 | Edmondson 1996 | Better-led units reported *more* errors | Units with stronger leadership and relationships had higher *detected* error rates, read as more reporting. Seen only via PSNet; 8 units | Confirmed (secondary) | [Edmondson 1996] |

**Summary of the doc.** Its quantitative claims about cognitive traps hold up well (Wason, Hart, Graber, Singh, Flyvbjerg, Bilalić's 3 SD). Its attributions are looser: Polanyi's year, the "unknown knowns" definition, the IOED sample, the Fernbach "hardening" claim and the Feduzi year all needed correcting. It presents several *methods* (premortem, ACH, diagnostic checklists, KAC) as if their effect were proven, when the primary sources offer little evidence or say outright that the methods are unevaluated.

---

## 2. The framework, checked against primary sources

### 2.1 The four quadrants

| Quadrant | Grounded definition | Source |
|---|---|---|
| **Known known** | "Things we know we know." | [DoD 2002] |
| **Known unknown** | "We know there are some things we do not know." Rumsfeld later called these "gaps that we know exist". | [DoD 2002; Rumsfeld 2011] |
| **Unknown unknown** | "The ones we don't know we don't know." Rumsfeld says genuine surprises come from this quadrant. In decision theory it is an *incomplete state space*: possibilities missing from the decision-maker's "small world" (the term is Savage's, used by Feduzi & Runde). | [DoD 2002; Feduzi & Runde 2014] |
| **Unknown known** | Not in the briefing. There are two separate senses. (a) **Tacit**: "we can know more than we can tell". (b) **Disavowed**: what a group "does not like to know" [Daase & Kessler 2007], or Žižek's disavowed beliefs and practices. | [Polanyi 1966; Žižek 2004; Daase & Kessler 2007] |

Two further sources show that a self-declared known known is often a *false* known known, so aHoy should treat it as a fifth, practical state:
- People rate their understanding of how things work far higher than they can explain it [Rozenblit & Keil 2002].
- Confidence in an initial diagnosis stops further search (premature closure) [Graber et al. 2005].

### 2.2 Transitions and what drives them

| Transition | Method | What the evidence shows | Strength |
|---|---|---|---|
| **False known known → known unknown** | Generate a *mechanistic* explanation, then answer a diagnostic question | Self-ratings drop after explaining and drop again after a diagnostic question; replicated across 12 studies [Rozenblit & Keil 2002]. Mechanistic explanation lowers rated understanding; listing reasons does not [Fernbach et al. 2013] | **Strong empirical** |
| False known known → known unknown | Retrieval test instead of re-reading | Testing beats restudy at 2 days and 1 week, while restudy *raises confidence* [Roediger & Karpicke 2006]; supported by a meta-analysis [Rowland 2014] | **Strong empirical** |
| Unknown known (tacit) → known unknown | Probes anchored to concrete cases (e.g. the Critical Decision Method) | Not checked here; the doc cites practitioner case studies only | **Practitioner heuristic** |
| Unknown known (assumption) → known unknown | Key Assumptions Check: write the analytic line, list stated and unstated premises, challenge each, keep the "must be true" ones | Described in the primer with no outcome data [CIA 2009] | **Practitioner heuristic** |
| Unknown unknown → known unknown | Outside view / reference class | The inside view anchors on plans and scenarios [Kahneman & Lovallo 1993]. Forecast distributions have heavy tails [Flyvbjerg & Budzier 2011] | **Moderate** (strong on the base rates, but the evidence that RCF works comes mostly from its originators) |
| Unknown unknown → known unknown | Counterfactual and "Baconian" expansion of the state space | Formal argument only [Feduzi & Runde 2014; Feduzi et al. 2022] | **Theoretical** |
| Unknown unknown → known unknown | Premortem (prospective hindsight) | The 1989 source found *temporal perspective had little influence*; outcome certainty changed explanation style. Accuracy was not measured [Mitchell et al. 1989] | **Weak** (widely used, thin evidence) |
| Unknown unknown → known unknown | Co-evolution: try a partial solution and let it expose the problem | Protocol data from 9 designers [Dorst & Cross 2001]; formal model [Hatchuel & Weil 2009] | **Moderate / theoretical** |
| Known unknown → known known | Seek disconfirming tests; compare competing hypotheses | Positive testing fails when the hypothesis is narrower than the truth [Wason 1960; Klayman & Ha 1987]. ACH as a formal procedure did not improve analysts' judgements in a randomized test [Dhami et al. 2019] | Bias: **strong**. ACH as a fix: **weak** |
| Known unknown → known known | Prioritise by value of information | Information has value only if it can change the decision [Howard 1966] | **Theoretical (normative)** |
| Any → surfaced in a group | Psychological safety | Associated with learning behaviour; efficacy is not, once safety is controlled [Edmondson 1999] | **Moderate** (correlational field study) |

What blocks these transitions is better documented than what drives them:
- People prefer congenial information (d = 0.36), and the bias reverses only when uncongenial information is useful for a current goal (d = −0.39, k = 11) [Hart et al. 2009].
- Experts' attention stays on the familiar solution [Bilalić et al. 2008b], unless that solution is an obvious blunder [Sheridan & Reingold 2013].
- Premature closure is the commonest cognitive cause of diagnostic error [Graber et al. 2005].

---

## 3. How far to trust a human's declared known knowns

**Main finding: a bare self-declaration is weak evidence.** It is weakest for *explanatory* ("I know how X works") and *hard* material, and it gets much better when a cheap check produces performance data.

1. **People overestimate, but the Dunning-Kruger pattern is partly a statistical artifact.** In Kruger & Dunning's four studies, bottom-quartile scorers sat at the 12th percentile but placed themselves at the 62nd [Kruger & Dunning 1999]. Critics show that the usual quartile plot produces this shape from noise plus regression to the mean [Nuhfer et al. 2016]. With valid tests (Glejser heteroscedasticity, quadratic regression; n = 929), Gignac & Zajenkowski found no Dunning-Kruger effect for intelligence [Gignac & Zajenkowski 2020]. A later representative-sample reanalysis reports a small but significant effect (Dunkel et al. 2023, seen only via secondary sources). **Safe reading:** the claim that self-assessment correlates poorly with skill holds up; the claim that the least skilled are uniquely unaware is smaller than first reported.
2. **"Overconfidence" covers three different errors** [Moore & Healy 2008]: overestimation, overplacement and overprecision. On *hard* tasks people overestimate their own performance; on easy tasks they underestimate it. Overprecision is the most persistent. aHoy's inputs (papers, unfamiliar repos) are often hard, which is where overestimation lives.
3. **Self-assessment against external measures is poor even among professionals.** In 13 of 20 comparisons, physicians' self-assessment showed little, no or an inverse relation to external measures. The worst accuracy was among the least skilled and the most confident [Davis et al. 2006].
4. **Explanatory knowledge is the most inflated kind.** The illusion is much weaker for facts, procedures and narratives [Rozenblit & Keil 2002]. The phrasing of the claim matters: "I know what X is" is more reliable than "I know how X works".
5. **Feeling-of-knowing is inferred, not read off memory.** It rests on how accessible partial information is, not on privileged access to memory [Koriat 1993; first measured by Hart 1965]. Familiarity, such as having seen a term before, can therefore produce a confident "I know this".
6. **Timing matters.** Judgments of learning made *shortly after* study are poor; *delayed* ones are "extremely accurate" [Nelson & Dunlosky 1991].
7. **Overconfidence has a cost.** Learners who judge an item as known stop studying it too early, which lowers retention. This is the claim in the title of Dunlosky & Rawson 2012 and the way citing papers describe it; the full text was not read [Dunlosky & Rawson 2012].
8. **Calibration** has been studied since the 1970s. Its classic review is Lichtenstein, Fischhoff & Phillips (1982). The "hard-easy effect" it reports is partly contested on methodological grounds (secondary sources; the chapter was not read) [Lichtenstein et al. 1982].

**Checks that have evidence behind them, cheapest first:**

| Check | What it converts | Evidence |
|---|---|---|
| Ask for a one-paragraph *mechanistic* explanation (not reasons), then a self re-rating | False "I understand how" → known unknown | [Rozenblit & Keil 2002; Fernbach et al. 2013] |
| One diagnostic question that needs the mechanism | Same, with a sharper drop (the T3 rating) | [Rozenblit & Keil 2002] |
| A short retrieval quiz instead of "do you know X?" | Declared → measured; also improves retention | [Roediger & Karpicke 2006; Rowland 2014] |
| Pretest questions on *unknowns* before the explanation | Wrong answers still help: in the posttest, items failed on the pretest were learned better than with extra study time | [Richland et al. 2009] |
| Re-ask "still known?" after a delay, not straight away | Better calibrated self-judgment | [Nelson & Dunlosky 1991] |
| Combine many observations rather than trusting one | A probabilistic mastery estimate. Knowledge tracing models it with four parameters (prior, learn, guess, slip); a common mastery threshold is P ≥ 0.95. Parameters can be non-identifiable (secondary) | [Corbett & Anderson 1994] |
| State the *level* of the claim (remember / understand / apply / analyze / evaluate / create) and its *type* (factual / conceptual / procedural / metacognitive) | Makes "I know X" testable at a defined level | [Krathwohl 2002, summarising Anderson & Krathwohl 2001] |

**The model's own confidence is evidence too, and it is weak.** In brief:
- Large models are fairly well calibrated on multiple-choice questions in the right format, and P(True) self-evaluation improves when the model sees several of its own samples. P(IK), the model's estimate that it knows the answer, struggles with calibration on new tasks [Kadavath et al. 2022].
- For RLHF models, *verbalized* confidence was better calibrated than token probabilities [Tian et al. 2023].
- Another evaluation found verbalized confidence highly overconfident, mostly in the 80–100% range. Agreement across several sampled answers helped [Xiong et al. 2024].

These results conflict. The safe conclusion is that a single `confidence: high` label from one generation should not count as validation.

---

## 4. Implications for aHoy (design inference, not research findings)

> Everything in this section is design inference. Each item names the finding it rests on. Items marked **⚠ invariant** would conflict with SPEC.md as written. Items marked **Ask first** touch the schema or API.

### 4.1 The known-knowns confirmation step (before the overview node)

- **I1. Record declarations as *declared*, never as *validated*.** Evidence: §3 points 1–4. A captain's "I know this" should get its own state, *declared known*, separate from *validated known*.
- **I2. Elicit claims, not topics, and tag the level.** Evidence: §3 point 4 and Krathwohl 2002. Example: "I can explain how attention works", not just "attention". Make explanatory claims the default target for checks, since they are the most inflated.
- **I3. Check only the load-bearing few.** Evidence: Howard 1966 and the KAC "must be true" filter. Check the 1–3 declared items the overview depends on most, with one mechanistic-explanation prompt or one diagnostic question each. Do not use a "rate yourself 1–7" slider, which measures the inflated quantity itself.
- **I4. Ask for mechanism, never reasons.** Evidence: Fernbach et al. 2013. "Why do you believe X?" does not move people; "walk through how X produces Y" does.
- **I5. Questions about unknowns are cheap even when the captain fails them.** Evidence: Richland et al. 2009. A failed pretest still helps later learning, so a "quiz me first" option on the root carries little risk.
- **I6. Where the step lives. ⚠ invariant (D9: a step never pauses).** The confirmation must not be a model turn that waits for the captain mid-step. Two options fit the invariants:
  - (a) A deterministic pre-session form, with no model call.
  - (b) An *intake step* that ends normally in a waypoint listing candidate prerequisite claims extracted from the source. The captain marks them in the UI, and a second step builds the overview with those marks in its context.
  Option (b) makes the declarations part of the root path, so every branch inherits them (path-only context holds). **Ask first:** a new node kind or field.
- **I7. Delay re-confirmation.** Evidence: Nelson & Dunlosky 1991. Do not ask "still known?" right after the captain reads a node; offer it later, for example on revisiting the branch.

### 4.2 Epistemic status for nodes and claims

- **I8. Give each key point a status**, for example: `declared_by_captain`, `checked_by_captain` (passed or failed), `model_claim_with_verified_ref`, `model_claim_unreferenced`, `open_question`. Evidence: §3, and the existing `CodeRef.valid` flag, which is already a harness-verified signal stronger than the model's own `confidence`. **Ask first:** a Waypoint schema change.
- **I9. Treat `confidence` as weak.** Evidence: Kadavath, Tian, Xiong. If it is kept, derive it from agreement across samples or from checked refs rather than one verbalized label. Agreement needs extra model calls, which costs quota.
- **I10. ⚠ invariant (append-only).** A claim moves from declared to validated over time, but nodes are append-only. Status changes must be recorded as new append-only rows (e.g. a `claim_events` table) or new child nodes, never as an `UPDATE`. **Ask first:** a schema change.
- **I11. ⚠ invariant (path-only context).** A session-wide learner model, such as knowledge-tracing estimates across all branches, would leak sibling-branch evidence into a node's context if passed to the model. Keep any cross-branch learner model in the UI only, or filter it to the node's ancestors.

### 4.3 Wedges (at most 8)

Candidate checks, with how strong their evidence is:

| Candidate wedge | Basis | Evidence strength |
|---|---|---|
| **Explain it back** (the captain writes the mechanism; the model critiques it in a child step) | IOED, Fernbach | Strong |
| **Quiz me** (2–3 retrieval questions as a child waypoint; answers go in through a Custom… style box, which starts the next step) | Testing and pretesting effects | Strong |
| **What would make this wrong?** (key assumptions plus counterfactuals) | KAC, Feduzi | Practitioner / theoretical |
| **Outside view** (how do comparable cases usually turn out?) | Kahneman & Lovallo, Flyvbjerg | Moderate |
| **Premortem** | Klein, Mitchell | Weak |

**⚠ invariant (≤ 8 wedges).** Today's layout is 5 fixed wedges, up to 4 model moves and the conditional Allow blocked…. Adding fixed wedges trims model moves first. Options: replace one fixed wedge; add a single "Check…" wedge that opens a submenu; or have the system prompt steer the model to propose a check as one of its 0–4 next_moves when a node rests on declared knowledge. The order of the table suggests "Explain it back" and "Quiz me" have the best evidence; premortem the weakest.

### 4.4 Stopping rules

- **I12. Only the captain stops**, so stopping rules are UI hints, never model stops (D9 holds).
- **I13. Value-of-information hint.** Evidence: Howard 1966. When the model proposes next moves, it could tag each with the goal or decision it would affect. Moves that affect nothing the captain declared as a goal are candidates to drop. This needs a declared goal at intake.
- **I14. Mastery hint.** Evidence: Corbett & Anderson 1994. Mark a claim "validated" only after more than one passed check (the BKT idea of combining observations), not after one self-report.
- **I15. Guard against premature closure and congenial search.** Evidence: Graber 2005, Hart 2009. When a branch has gone several levels deep on one explanation with no disconfirming move, a "What would make this wrong?" suggestion is justified. Framing it as useful for the captain's goal matches Hart's finding that uncongenial information is chosen when it serves a goal.

---

## 5. Open questions

1. **No direct evidence for LLM tutors.** None of these sources test whether a known-knowns intake improves outcomes in an LLM-guided explanation tree. The transfer is inferred.
2. **How to surface tacit unknown knowns in text.** The Critical Decision Method evidence comes from interviews; whether a text wedge can reproduce it is untested.
3. **The burden of checks.** How many checks a captain will tolerate before they stop declaring at all is untested. The doc offers nothing on this, and it was not searched.
4. **Size of the Dunning-Kruger effect.** The size of the effect (as opposed to the general poor correlation) is still disputed (Gignac & Zajenkowski 2020 vs Dunkel et al. 2023).
5. **Verbalized vs sampled confidence.** Tian 2023 and Xiong 2024 disagree; which works better for Gemini on aHoy's tasks is an empirical question for `ahoy-eval`.
6. **Mitchell et al. 1989 full text** was not read, so where Klein's "30%" comes from is unknown.
7. **Inputs other than repos.** The research says nothing specific about extracting candidate claims from videos or papers for the intake step.

---

## 6. Sources

P = primary source reached (the full text, or the publisher's or index's abstract). P-cite = bibliographic details confirmed (via Crossref, the publisher or an index) but the text not read. S = only secondary sources reached.

- [DoD 2002] DoD News Briefing, Rumsfeld & Myers, 12 Feb 2002. Avalon Project copy: https://avalon.law.yale.edu/sept11/dod_brief146.asp (P)
- [Rumsfeld 2011] Rumsfeld, D. *Known and Unknown: A Memoir*. Sentinel, 2011. Author's note: https://www.rumsfeld.com/about/page/authors-note (P, author's own site)
- [Luft & Ingham 1955] Luft, J., Ingham, H. "The Johari window, a graphic model of interpersonal awareness." *Proc. Western Training Laboratory in Group Development*, UCLA, 1955. (S)
- [Polanyi 1966] Polanyi, M. *The Tacit Dimension*. Doubleday, 1966, p. 4. (S; book not opened)
- [Žižek 2004] Žižek, S. "What Rumsfeld doesn't know that he knows about Abu Ghraib." *In These Times*, May 2004. https://inthesetimes.com/article/what-rumsfeld-doesn-know-that-he-knows-about-abu-ghraib (S; page returned 403)
- [Žižek 2006] Žižek, S. "Philosophy, the 'unknown knowns,' and the public use of reason." *Topoi* 25(1–2):137–142. https://doi.org/10.1007/s11245-006-0021-2 (P-cite)
- [Daase & Kessler 2007] Daase, C., Kessler, O. "Knowns and unknowns in the 'War on Terror'." *Security Dialogue* 38(4):411–434. https://doi.org/10.1177/0967010607084994 (P, abstract)
- [Snowden & Boone 2007] Snowden, D., Boone, M. "A leader's framework for decision making." *HBR* 85(11), Nov 2007. (S)
- [Kurtz & Snowden 2003] Kurtz, C., Snowden, D. "The new dynamics of strategy." *IBM Systems Journal* 42(3):462–483. https://doi.org/10.1147/sj.423.0462 (P-cite)
- [Rozenblit & Keil 2002] "The misunderstood limits of folk science: an illusion of explanatory depth." *Cognitive Science* 26:521–562. https://pmc.ncbi.nlm.nih.gov/articles/PMC3062901/ (P, full text)
- [Fernbach et al. 2013] Fernbach, Rogers, Fox, Sloman. "Political extremism is supported by an illusion of understanding." *Psych Science* 24(6):939–946. https://doi.org/10.1177/0956797612464058 (P, abstract)
- [Wason 1960] "On the failure to eliminate hypotheses in a conceptual task." *QJEP* 12(3):129–140. https://doi.org/10.1080/17470216008416717 (P, full text)
- [Klayman & Ha 1987] "Confirmation, disconfirmation, and information in hypothesis testing." *Psych Review* 94(2):211–228. https://doi.org/10.1037/0033-295X.94.2.211 (P-cite)
- [Hart et al. 2009] Hart, Albarracín, Eagly, Brechan, Lindberg, Merrill. "Feeling validated versus being correct." *Psych Bulletin* 135(4):555–588. https://doi.org/10.1037/a0015701 (P, full text via PMC4797953)
- [Bilalić et al. 2008a] "Inflexibility of experts—reality or myth?" *Cognitive Psychology* 56:73–102. https://doi.org/10.1016/j.cogpsych.2007.02.001 (P, abstract)
- [Bilalić et al. 2008b] "Why good thoughts block better ones." *Cognition* 108(3):652–661. https://doi.org/10.1016/j.cognition.2008.05.005 (P, abstract)
- [Sheridan & Reingold 2013] "The mechanisms and boundary conditions of the Einstellung effect in chess." *PLoS ONE* 8(10):e75796. https://doi.org/10.1371/journal.pone.0075796 (P, full text)
- [Graber et al. 2005] Graber, Franklin, Gordon. "Diagnostic error in internal medicine." *Arch Intern Med* 165(13):1493–1499. https://doi.org/10.1001/archinte.165.13.1493 (P, abstract and page)
- [Singh et al. 2014] Singh, Meyer, Thomas. "The frequency of diagnostic errors in outpatient care." *BMJ Qual Saf* 23(9):727–731. https://doi.org/10.1136/bmjqs-2013-002627 (S, via index abstracts)
- [Klein 2007] Klein, G. "Performing a project premortem." *HBR* 85(9), Sept 2007. https://hbr.org/2007/09/performing-a-project-premortem (P, paywalled; the 30% sentence seen in reprints)
- [Mitchell et al. 1989] Mitchell, Russo, Pennington. "Back to the future: temporal perspective in the explanation of events." *J Behav Decis Making* 2(1):25–38. https://doi.org/10.1002/bdm.3960020103 (P, abstract via Crossref)
- [Kahneman & Lovallo 1993] "Timid choices and bold forecasts." *Management Science* 39(1):17–31. https://doi.org/10.1287/mnsc.39.1.17 (P, abstract)
- [Kahneman 2011] *Thinking, Fast and Slow*, ch. 23; also the Edge master class, 2007: https://www.edge.org/3rd_culture/kahneman07/kahneman07_index.html (S/P, the author's own words in excerpts)
- [Kahneman & Tversky 1979] "Intuitive prediction: biases and corrective procedures." *TIMS Studies in Management Science* 12:313–327. (S; volume and pages UNVERIFIED)
- [Flyvbjerg & Budzier 2011] "Why your IT project may be riskier than you think." *HBR* 89(9). https://arxiv.org/abs/1304.0265 (P, abstract)
- [CIA 2009] *A Tradecraft Primer: Structured Analytic Techniques*, March 2009. https://www.cia.gov/resources/csi/static/955180a45afe3f5013772c313b16face/Tradecraft-Primer-apr09.pdf (P, full text)
- [Heuer 1999] Heuer, R. *Psychology of Intelligence Analysis*, ch. 8. CIA CSI. https://www.cia.gov/resources/csi/static/Pyschology-of-Intelligence-Analysis.pdf (P, full text)
- [Dhami et al. 2019] Dhami, Belton, Mandel. "The 'analysis of competing hypotheses' in intelligence analysis." *Applied Cognitive Psychology* 33:1080–1090. https://doi.org/10.1002/acp.3550 (S, abstract and citing papers)
- [Ely et al. 2011] Ely, Graber, Croskerry. "Checklists to reduce diagnostic errors." *Acad Med* 86(3):307–313. https://doi.org/10.1097/ACM.0b013e31820824cd (P, abstract)
- [Hatchuel & Weil 2003] "A new approach of innovative design: an introduction to C-K theory." ICED 03, Stockholm. https://www.designsociety.org/publication/24204/ (P, full text)
- [Hatchuel & Weil 2009] "C-K design theory: an advanced formulation." *Research in Engineering Design* 19(4):181–192 (online 2008). https://doi.org/10.1007/s00163-008-0043-4 (P-cite)
- [Dorst & Cross 2001] "Creativity in the design process: co-evolution of problem–solution." *Design Studies* 22(5):425–437. https://doi.org/10.1016/S0142-694X(01)00009-6 (P-cite; abstract via repository)
- [Howard 1966] "Information value theory." *IEEE Trans. Systems Science and Cybernetics* 2(1):22–26. https://doi.org/10.1109/TSSC.1966.300074 (P-cite)
- [Feduzi & Runde 2014] "Uncovering unknown unknowns: towards a Baconian approach to management decision-making." *OBHDP* 124(2):268–283. https://doi.org/10.1016/j.obhdp.2014.04.001 (P, abstract)
- [Feduzi et al. 2022] Feduzi, Faulkner, Runde, Cabantous, Loch. "Heuristic methods for updating small world representations in strategic situations of Knightian uncertainty." *AMR* 47(3):402–424. https://doi.org/10.5465/amr.2018.0235 (S, abstract via repositories)
- [Edmondson 1999] "Psychological safety and learning behavior in work teams." *ASQ* 44(2):350–383. https://doi.org/10.2307/2666999 (P, abstract)
- [Edmondson 1996] "Learning from mistakes is easier said than done." *J Applied Behavioral Science* 32(1):5–28. (S, PSNet summary)
- [Kruger & Dunning 1999] "Unskilled and unaware of it." *JPSP* 77(6):1121–1134. https://doi.org/10.1037/0022-3514.77.6.1121 (P, abstract)
- [Nuhfer et al. 2016] "Random number simulations reveal how random noise affects … self-assessed competency." *Numeracy* 9(1):4. https://doi.org/10.5038/1936-4660.9.1.4 (S, abstract listing)
- [Gignac & Zajenkowski 2020] "The Dunning-Kruger effect is (mostly) a statistical artefact." *Intelligence* 80:101449. https://doi.org/10.1016/j.intell.2020.101449 (P, abstract)
- Dunkel, Nedelec, van der Linden 2023. *Intelligence* 96:101717. (S)
- [Moore & Healy 2008] "The trouble with overconfidence." *Psych Review* 115(2):502–517. https://doi.org/10.1037/0033-295X.115.2.502 (P, abstract)
- [Davis et al. 2006] "Accuracy of physician self-assessment compared with observed measures of competence." *JAMA* 296(9):1094–1102. (S, abstract via index and commentary)
- [Lichtenstein et al. 1982] Lichtenstein, Fischhoff, Phillips. "Calibration of probabilities: the state of the art to 1980." In Kahneman, Slovic, Tversky (eds.), *Judgment under Uncertainty*, CUP, pp. 306–334. (S)
- [Hart 1965] "Memory and the feeling-of-knowing experience." *J Educ Psych* 56(4):208–216. https://doi.org/10.1037/h0022263 (P-cite)
- [Koriat 1993] "How do we know that we know? The accessibility model of the feeling of knowing." *Psych Review* 100(4):609–639. https://doi.org/10.1037/0033-295X.100.4.609 (P, abstract)
- [Nelson & Dunlosky 1991] "…The 'delayed-JOL effect'." *Psych Science* 2(4):267–271. https://doi.org/10.1111/j.1467-9280.1991.tb00147.x (P, abstract)
- [Dunlosky & Rawson 2012] "Overconfidence produces underachievement." *Learning and Instruction* 22(4):271–280. https://doi.org/10.1016/j.learninstruc.2011.08.003 (P-cite; findings via citing papers)
- [Roediger & Karpicke 2006] "Test-enhanced learning." *Psych Science* 17(3):249–255. https://doi.org/10.1111/j.1467-9280.2006.01693.x (P, abstract)
- [Rowland 2014] "The effect of testing versus restudy on retention: a meta-analytic review." *Psych Bulletin* 140(6):1432–1463. https://doi.org/10.1037/a0037559 (P, abstract; the pooled g ≈ 0.50 comes only from secondary sources)
- [Richland et al. 2009] Richland, Kornell, Kao. "The pretesting effect." *J Exp Psych: Applied* 15(3):243–257. https://doi.org/10.1037/a0016496 (P, abstract)
- [Corbett & Anderson 1994] "Knowledge tracing: modeling the acquisition of procedural knowledge." *UMUAI* 4(4):253–278 (Crossref issue date 1995). https://doi.org/10.1007/BF01099821 (P-cite; parameter and threshold conventions from secondary sources)
- [Krathwohl 2002] "A revision of Bloom's taxonomy: an overview." *Theory Into Practice* 41(4):212–218. https://doi.org/10.1207/s15430421tip4104_2 (P-cite). Book: Anderson & Krathwohl (eds.) 2001, Longman. (S)
- [Kadavath et al. 2022] "Language models (mostly) know what they know." arXiv:2207.05221. https://arxiv.org/abs/2207.05221 (P, abstract)
- [Tian et al. 2023] "Just ask for calibration." EMNLP 2023. https://arxiv.org/abs/2305.14975 (P, abstract)
- [Xiong et al. 2024] "Can LLMs express their uncertainty?" ICLR 2024. https://arxiv.org/abs/2306.13063 (P, abstract)
- Secondary report reviewed: the user-supplied Google Doc (untrusted; used only to list the claims checked).
