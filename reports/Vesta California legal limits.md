# California private K-12 school: legal limits on face recognition and campus video

> Haiku low-effort research brief, 2026-12-08; load-bearing claims spot-checked by a Fable fact-check; not legal advice

## 1. Biometric and privacy statutes

**Answer:** CCPA likely does not reach a nonprofit school. A for-profit school is covered only if it passes a revenue, data-volume, or data-sale threshold. Civ. Code 1798.81.5 requires reasonable security for personal information, and biometric identifiers count when paired with a name. I found no California statute that regulates private-sector face recognition in schools. Labor Code 1051's application to staff embeddings is unsettled.

- CCPA covers only entities "organized or operated for the profit or financial benefit of its shareholders or other owners" ([source](https://california.public.law/codes/ca_civ_code_section_1798.140)). The revenue threshold is over $25M, with an unverified CPPA inflation adjustment. Other triggers are 100,000+ consumers or 50%+ of revenue from selling or sharing data.
- Bill status (secondary reporting, not chaptered text): AB 1883 was reported signed September 30, 2026. It bars AI tools that infer employees' emotions and collects neural data, with a $500 penalty per violation. Vendor and law-firm reporting says it takes effect January 1, 2027 ([KQED](https://www.kqed.org/news/12102337/newsom-signs-slate-of-ai-workplace-laws-barring-robo-bosses-and-surveillance)). AB 1331 was reported signed as Chapter 851, limited to workplace bathroom surveillance ([CalMatters](https://calmatters.digitaldemocracy.org/bills/ca_202520260ab1331)). One source calls it killed, so the status is in conflict.
- SB 1189 (2021-22) would have required opt-in consent for private-entity biometric collection. I found no evidence it passed ([Biometric Update](https://www.biometricupdate.com/202204/consent-legislation-progresses-in-california-biometrics-would-be-reined-in)).

## 2. Audio and video recording, and signage

**Answer:** Ed. Code 51512 bars recording in classrooms without teacher and principal consent. Its reach to private schools is not settled by the text. Penal Code 632 targets audio of confidential conversations. Labor Code 435 bars recording employees in restrooms, locker rooms, and changing rooms.

- Ed. Code 51512 covers "elementary and secondary schools" and does not say whether private schools are included ([FindLaw](https://codes.findlaw.com/ca/education-code/edc-sect-51512.html)). In *Evens* (1999), the court held that 51512 and 632 do not bar use of tapes in disciplinary proceedings. That case involved a public district ([Justia](https://law.justia.com/cases/california/court-of-appeal/4th/77/320.html)).
- Penal Code 632 requires all-party consent to record confidential communications and is not limited to public entities ([Justia](https://law.justia.com/codes/california/code-pen/part-1/title-15/chapter-1-5/section-632)). Soundless video was treated as outside the wiretap statute in *People v. Drennan* (secondary summary, not checked against the opinion) ([RCFP](https://www.rcfp.org/soundless-videotaping-not-recording-under-wiretap-statute/)).
- Labor Code 435(a) bars audio or video recording of employees in restrooms, locker rooms, or changing rooms. Under 435(b), no such recording may be used. It applies to private employers ([public.law](https://california.public.law/codes/labor_code_section_435)).
- I found no statute requiring CCTV signage at private schools. Signage is described as best practice only ([Recording Law](https://www.recordinglaw.com/us-laws/surveillance-camera-laws/california-surveillance-camera-laws/); low confidence).

## 3. Federal rules: FERPA, COPPA, FTC

**Answer:** FERPA probably does not apply to a school that receives no ED program funds. COPPA is indirect for in-person CCTV. The FTC's 2023 statement and the Rite Aid order are the strongest guidance on testing, false positives, and safeguards.

- FERPA covers institutions that receive ED funds. Private elementary and secondary schools without that funding are generally exempt ([ED](https://studentprivacy.ed.gov/faq/which-educational-agencies-or-institutions-does-ferpa-apply)). Pell Grants and Guaranteed Student Loans paid to the school can count as funds ([34 CFR 99.1](https://www.law.cornell.edu/cfr/text/34/99.1)). Confirm before relying on the exemption.
- The amended COPPA Rule (effective June 23, 2025) lists faceprints and facial templates as personal information. Compliance was due April 22, 2026 ([Federal Register](https://www.govinfo.gov/content/pkg/FR-2025-04-22/html/2025-05904.htm)). It applies to online services directed to children, so it matters only if a child-facing portal stores these data.
- The FTC's May 18, 2023 biometric policy statement says unsupported accuracy claims can be deceptive. Secondary summaries describe it as nonbinding. Exact wording was not verified ([FTC](https://www.ftc.gov/node/81034)).
- Rite Aid (announced December 19, 2023): the FTC alleged facial recognition was deployed without accuracy testing and produced thousands of false positives. The proposed order bars surveillance use for five years and requires deletion. It takes effect only after bankruptcy court approval, and that approval is unverified ([FTC](https://www.ftc.gov/news-events/news/press-releases/2023/12/rite-aid-banned-using-ai-facial-recognition-after-ftc-says-retailer-deployed-technology-without)). These are allegations in a settlement, not findings on the merits.

## 4. Discrimination exposure

**Answer:** Religious head-covering rules for staff are the clearest exposure. A flagging rule that treats face coverings as suspicious would be hard to defend. Unruh applicability to a school's internal security use is unverified. No California case or agency guidance on face-recognition misidentification was found.

- FEHA covers religious dress, including head or face coverings. A proposed accommodation is not reasonable if it segregates the employee from the public or other employees. Employers must accommodate unless they prove undue hardship ([2 CCR 11060](https://www.law.cornell.edu/regulations/california/2-CCR-11060)).
- Unruh covers business establishments and lists disability and medical condition. Statute text was not fetched ([CA DOR](https://dor.ca.gov/Home/UnruhCivilRightsAct)).
- NIST IR 8280 (December 2019) tested 189 algorithms from 99 developers. It found demographic differentials in most, with the largest effects at the oldest and youngest ages. These are lab results, and figures come from summaries ([NIST](https://www.nist.gov/publications/face-recognition-vendor-test-part-3-demographic-effects)).
- In 2019 the ACLU of Northern California tested a face-recognition tool against 25,000 arrest photos. It produced 26 false matches among the 120 state legislators. The tool was unnamed ([ACLU NorCal](https://www.aclunorcal.org/news/facial-recognition-technology-falsely-identifies-26-california-legislators-mugshots)).

## 5. Consent, retention, and accuracy reference

**Answer:** Illinois BIPA is a reference model only. California's Ed. Code 49076 governs districts, not private schools. Accuracy on CCTV-quality footage is poorly studied.

- BIPA requires a public retention and destruction policy and written release. Full text was not retrieved, and 2024-2026 amendments are unverified ([ILGA](https://ilga.gov/legislation/ilcs/ilcs3.asp?ActID=3004)).
- Ed. Code 49076 bars districts from disclosing pupil records without written consent ([public.law](https://california.public.law/codes/ca_educ_code_section_49076)). Private school status requires counsel review.
- One district policy destroys unretained surveillance video after 30 days. It is not statute ([MVWSD](https://mvwsd.org/district_business/board_policies/business_operations_3000/3515_b_p___campus_security)).
- NIST notes false-negative rates depend strongly on image quality ([NIST FRVT](https://pages.nist.gov/frvt/html/frvt_demographics.html)). GAO found real-world performance far less studied than lab testing ([GAO-24-106293](https://www.gao.gov/assets/d24106293.pdf)).

## Limits for Vesta

1. **No audio on cameras.** Rules out microphone-enabled cameras (51512, 632).
2. **No cameras or recording in restrooms, locker rooms, or changing rooms.** Rules out placements that cover these spaces (435).
3. **Staff enrollment needs counsel sign-off.** Use written, informed consent. Do not send staff embeddings or photos to vendors until Labor Code 1051 is resolved ([CalChamber](https://california.public.law/codes/labor_code_section_1051)).
4. **Students stay unenrolled and blurred.** This matches the 49076 and pupil-record risk.
5. **Test before any pilot.** Measure per-group accuracy on the actual camera footage and track false positives (Rite Aid, NIST). Rules out using live matches without testing.
6. **Human review; matches stay advisory.** Consistent with AGENTS.md.
7. **Short retention and security controls** under 1798.81.5.
8. **No red-border flag for face coverings or "suspicious" appearance.** This conflicts with FEHA religious-accommodation rules, carries unverified Unruh risk, and breaks the AGENTS.md ban on inferring intent or traits. Flag only observed behavior with evidence and human review.
9. **Intruder tracking on campus** was not researched here.

## Conflicts and gaps

- AB 1331 status conflicts between sources. AB 1883 chaptering is unverified against leginfo, which returned 403.
- CCPA text and 1798.81.5 come from a third-party mirror, not leginfo.
- Civil Code 51 text was not fetched. Whether Unruh reaches a school is unknown.
- Ed. Code 51512 and private-school coverage are unresolved.
- Drennan was not checked in the opinion.
- Rite Aid order approval and the 2023 FTC statement's status after 2025 are unverified.
- AB 1651 and SB 1189's final status are unverified.
- NIST figures come from summaries. The ACLU test is from 2019.
- CCPA employee-data coverage and nonprofit common-control questions were not researched.

This is research, not legal advice. Have California counsel review staff consent, 1051, and the Unruh and FEHA exposure before any pilot.

## Corrections from the fact-check

- Labor Code 1051 covers requiring a photo or fingerprint from an employee as a condition of employment, when it is given to a third party. Voluntary local enrollment does not meet those elements. This narrows the 1051 points in section 1 and Limits item 3.
- The FEHA religious-dress citation is Gov. Code 12926(q), 12940(l)(2), and 2 CCR 11062(a). It is not 2 CCR 11060, which section 4 cites.
