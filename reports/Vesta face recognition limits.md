# Face recognition allowlists and 'suspicious' flagging: technical limits

> Haiku low-effort research brief, 2026-12-08; load-bearing claims spot-checked by a Fable fact-check; not legal advice

## 1. Face resolution and accuracy at CCTV range

**Answer:** No verified error-rate curve exists for faces at 20-50 ft. Video identification is much harder than portrait matching, so campus face matches at that range should be treated as unreliable.

- NIST IR 8173 (FIVE, 2017) tested 36 algorithms from 16 suppliers on 109 hours of non-cooperative video. Galleries were capped at 48,000 because low video quality undermines accuracy. Occlusion, looking away, hats, and phone use were major problems. [NIST IR 8173](https://nvlpubs.nist.gov/nistpubs/ir/2017/NIST.IR.8173.pdf) Algorithms were submitted in December 2015, so newer systems may do better.
- Human matching falls as inter-pupillary distance (IPD) shrinks: 66.2% at 30 px, 58.3% at 15 px, 50.7% at 10 px, 35.9% at 5 px. [Merino et al. 2025](https://arxiv.org/html/2503.20108v1) The paper does not give a reliable-recognition threshold.
- A forensic guideline quoted second-hand says FR "typically work[s] better with 64 to 128 pixels" between eye centers. [Peepers & Pixels](https://arxiv.org/html/2503.20108v1) This is not a NIST threshold, and the excerpt was trimmed. Low confidence.
- Children and the elderly show higher false positives in NIST IR 8280. [NIST IR 8280](https://nvlpubs.nist.gov/nistpubs/ir/2019/NIST.IR.8280.pdf) This comes from a search snippet, so confidence is low.
- Demographic gaps: NIST IR 8280 reports false positive differentials "often 10x to over 100x", with false negatives usually below 3x. [NIST IR 8280](https://nvlpubs.nist.gov/nistpubs/ir/2019/NIST.IR.8280.pdf) The differentials matter most in one-to-many search.

## 2. Open-set allowlist error rates

**Answer:** No source gives false-reject or false-alarm rates for a 500-2000 person gallery under CCTV conditions. The mechanics are clear, though.

- Threshold choice trades the two errors. Raising the threshold lowers false positive identification rate (FPIR) and raises false negative identification rate (FNIR). [NIST FRVT 1:N](https://pages.nist.gov/frvt/html/frvt1N.html)
- False alarms grow with gallery size. NIST gives FPIR(τ) = N × FMR(τ) under a simplifying assumption. [NIST demographics implications](https://pages.nist.gov/frvt/reports/demographics/implications_for_1N.pdf) Applied to a 1,000-person gallery, a per-comparison false match rate of 0.0001 gives roughly 0.1, which is my arithmetic from that formula, not a sourced figure.
- Every non-enrollee passing a camera is an open-set probe. Under an "unmatched means red box" rule, every enrolled person who fails to match also becomes a red box, so FNIR directly produces false alarms.
- The demographic gap is larger in 1:N than in 1:1. [arXiv 2106.08049](https://arxiv.org/abs/2106.08049)
- Child enrollment decays with age gap. A YFA study reports 87.24% match after 6 years and 71.32% after 8. [arXiv 2408.07225](https://arxiv.org/abs/2408.07225) These figures come from a search summary, so confidence is low.
- A NeoFace evaluation reports adult-calibrated thresholds yielding 0.7-1.3% false accepts for 4-6 year olds at a 3-year gap. [arXiv 2408.07225](https://arxiv.org/abs/2408.07225) Unverified.
- A 2026 preprint says synthetic-augmented fine-tuning reduces child error across 6-36 month gaps, with no numeric gain in the abstract. [arXiv 2601.01689](https://arxiv.org/abs/2601.01689)

## 3. Masks, coverings, and suspicious-behavior flags

**Answer:** Masked-face matching is poor even under lab conditions. No validated detector for covered faces exists, and no study measures disparate impact of covered-face or appearance-based flags.

- NISTIR 8311 found that even the best of 89 algorithms had "error rates between 5% and 50%" on digitally masked faces. Unmasked, the best failed about 0.3% of the time. [NIST IR 8311](https://nvlpubs.nist.gov/nistpubs/ir/2020/NIST.IR.8311.pdf)
- NISTIR 8331 added 65 algorithms. Some error rates fell "by as much as a factor of 10", but competitive algorithms still failed on 10-40% of masked images. When both images are masked, false match rates were 10-100x higher. [NIST news](https://www.nist.gov/news-events/news/2020/12/face-recognition-software-shows-improvement-recognizing-masked-faces)
- Both NIST masked tests used digital masks, not real worn masks. [NIST 6A](https://www.nist.gov/publications/ongoing-face-recognition-vendor-test-frvt-part-6a-face-recognition-accuracy-masks-using)
- NIST reportedly discontinued the 1:1 face mask benchmark as of 2024-02-22. [NIST FRTE mask](https://pages.nist.gov/frvt/html/frvt_facemask.html) Snippet only, low confidence.
- Sunglasses and scarves: academic results come from small controlled datasets, and the authors note real-world occlusion is harder. [PMC3914590](https://pmc.ncbi.nlm.nih.gov/articles/PMC3914590) Low confidence.
- Body-motion suspicious-behavior detection: Rowe and Chan report 66% on infrared and 64% on color video, with significant false alarms and misses. [Rowe & Chan](https://faculty.nps.edu/ncrowe/worldcomp11.htm) Low confidence.
- Adversarial mask patterns can attack both face recognition and mask detection. [arXiv 2201.06427](https://arxiv.org/pdf/2201.06427) Low confidence.

## 4. Local stacks, licensing, and biometric sensitivity

**Answer:** The InsightFace buffalo_l models are non-commercial. SFace (Apache 2.0) is the clearest permissive option. Anti-spoofing with certification is proprietary. Embeddings should be treated as biometric data.

- InsightFace code is MIT, but pretrained models are "for non-commercial research purposes only". Commercial use needs a separate license. [InsightFace README](https://raw.githubusercontent.com/deepinsight/insightface/HEAD/README.md) PyPI and mirror copies repeat the restriction. [PyPI insightface](https://pypi.org/project/insightface/0.7.2)
- OpenCV Zoo SFace models are "licensed under Apache 2.0 License". [OpenCV Zoo](https://github.com/opencv/opencv_zoo/tree/main/models/face_recognition_sface) The README gives no named benchmark.
- YuNet runs about 0.7 ms per FP32 inference at 160x120 on one machine. [OpenCV benchmark](https://github.com/opencv/opencv_zoo/blob/master/benchmark/README.md) Community number, not controlled for this hardware.
- SCRFD-2.5GF reports 93.8 AP (WIDER FACE easy) and 77.9 (hard) at 2.53 GFLOPs. [arXiv 2204.08978](https://arxiv.org/pdf/2204.08978) Secondary reproduction.
- The only iBeta Level 2 letter found is for a proprietary SDK, dated 2025-10-06. [iBeta letter](https://www.ibeta.com/wp-content/uploads/2025/10/251006-Identy-PAD-Level-2-Conformance-Letter.pdf) No open-source model with that certification was found.
- Embeddings can be inverted into recognizable faces. [arXiv 2411.03960](https://arxiv.org/abs/2411.03960)
- EU AI Act Article 5 prohibits real-time remote biometric identification in public spaces for law enforcement, with narrow exceptions. [AI Act Art. 5](https://artificialintelligenceact.eu/article/5/) EU only; not legal advice.

## 5. Non-biometric alternatives and school deployments

**Answer:** Documented school deployments show high cost, unverified accuracy, and regulatory retreat. No peer-reviewed study shows detection prevents incidents.

- Lockport NY turned on Aegis facial recognition in January 2020. After a challenge, the state banned it in schools, and the superintendent said the district has "no plans to" resume. [GovTech](https://www.govtech.com/education/k-12/lockport-to-abide-state-ban-on-facial-recognition-in-schools) Reported costs vary from $1.4M to nearly $4M. [ACLU](https://www.aclu.org/news/privacy-technology/new-york-school-district-seeks-facial-recognition)
- The FTC acted against Evolv in November 2024 for deceptive accuracy and false-alarm claims. The order bars unsupported claims, with no financial penalty, and "More than 800 schools in 40 states" had deployed the scanners. [FTC](https://www.ftc.gov/news-events/news/press-releases/2024/11/ftc-takes-action-against-evolv-technologies-deceiving-users-about-its-ai-powered-security-screening)
- IPVM field research found some schools with false alarm rates "up to 60%". [IPVM](https://ipvm.com/reports/evolv-false-alert) Medium confidence; not a controlled test.
- Evolv paid for the NCS4 test IPVM reviewed. Knife detection averaged about 53% and micro-compact pistol about 92%. [IPVM](https://ipvm.com/reports/9660)
- ZeroEyes and Omnilert publish no error rates. Omnilert says it is in more than 600 schools, with no accuracy figures. No independent peer-reviewed study was found. [Undark](https://undark.org/2026/02/13/as-more-schools-turn-to-ai-weapons-detection-questions-persist/)
- Verkada advertises a 15-minute repeat-alert suppression window. This is a vendor claim. [Verkada](https://www.verkada.com/blog/person-of-interest-notifications/)
- Clothing and posture re-ID is described as complementary when faces are hidden. [arXiv 2405.20465](https://arxiv.org/pdf/2405.20465) Academic only, with no school outcomes. Low confidence.

## Limits for Vesta

1. **No face-based identity at campus range.** Accuracy at 20-50 ft is unverified and video matching is weak. Face output must be advisory, low-confidence, and human-reviewed. This matches AGENTS.md: do not "infer or claim identity".
2. **Allowlist inverts the error cost.** Any miss on an enrolled person becomes a red box, and false positives grow with N. An "unknown means intruder" rule has no supported error budget.
3. **Minors need re-enrollment and their own calibration.** Adult thresholds do not transfer.
4. **Face matching cannot justify group-level suspicion.** The demographic false-positive gaps are large enough to rule this out.
5. **Covered faces cannot trigger a red box.** No validated covering detector exists, and no study covers hijabs, niqabs, or turbans.
6. **"Suspicious-looking" cannot trigger a red box.** Published behavior-detection accuracy is about 64-66% at best, and the product boundary forbids inferring intent.
7. **Color alone cannot encode state.** AGENTS.md requires keyboard access and no color-only encoding.
8. **Stored embeddings are biometric data.** Use SFace, or obtain a commercial InsightFace license, before any deployment.

Blind-spot mapping and depth were not covered by these findings.

## Conflicts and gaps

- Conflict: the YFA child figure (87.24% at 6 years) and the young-children study (94.9% TAR at 0.1% FAR over 36 months) use different datasets and metrics. Do not compare them.
- Conflict: Evolv's "up to 60%" false alarm figure is field research, while the FTC action covers deception, not measured rates.
- Gap: no NIST FNIR/FPIR numbers were read. The 0.003 FPIR operating point is unconfirmed.
- Gap: no NIST or ISO quality-vs-accuracy curves at 20-50 ft. Check ISO/IEC 29794-5 and FRTE quality pages.
- Gap: no real-world covering-detector precision or recall, no covering prevalence data, and no disparate-impact study.
- Gap: NIST FIVE 2024 results, NIST IR 8525, and the Scientific Reports 2023 paper were not retrieved.
- Gap: BIPA, GDPR Article 9, FERPA, and state school biometric rules were not researched.
- Dropped: the CREST review claim on human suspicious-behavior detection, since it had no URL of its own.

## Corrections from the fact-check

- YuNet is MIT-licensed, not Apache. SFace is Apache-2.0. Both ship in opencv-python 4.13 as cv2.FaceDetectorYN (YuNet) and cv2.FaceRecognizerSF (SFace).
- The "10-40%" figure attributed to NIST IR 8331 in section 3 was not found in the source. The best masked-face error was about 2.4-5%. False matches were 10-100x higher when both images were masked.
