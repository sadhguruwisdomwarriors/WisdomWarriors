# Wisdom Warriors Instagram Analytics — Specifications, Rules & Constraints

**File Location:** `/Users/sadhguruwisdomwarrior/.gemini/antigravity/scratch/WisdomWarriors/gemini.md`  
*(Root directory of the WisdomWarriors project)*

This document serves as the **single source of truth** for the **Wisdom Warriors Instagram Web Application**. It details the business logic, channel categorization, view calculations, collaboration & co-author rules, scraper configurations, and exhaustive filter taxonomies (mentions, tagged users, hashtags, captions).

> [!IMPORTANT]
> **PERMANENT INVIOLABILITY RULE:**  
> All formulas, channel classification rules, collaboration attribution mechanics, deduplication constraints, and filter taxonomies defined in this document are **strictly fixed**.  
> **Under NO circumstances should any future feature implementation, bug fix, or refactor modify, weaken, or omit these rules without explicit, prior user instruction.**

---

## 1. Channel Classification Architecture

Every channel monitored in the system belongs to one of two categories:

### A. Dedicated Channels (`category = 'Dedicated'`)
- **Core Principle:** Channels built specifically for Sadhguru, Isha Foundation, or consecrated spiritual content (e.g., `@with_shiva`, `@sadhguru_sharings`, `@ishafoundation`).
- **Rule:** **100% of all reel views are credited without any keyword/filter checks**.
- **No Keyword Check:** Does not check hashtags, mentions, tags, or captions. All reel uploads, collaborative reels, and historical decay deltas are included automatically.

### B. In-House Influencer (IHI) Channels (`category = 'In-house influencer'`)
- **Core Principle:** Personal creators or influencers who post a mix of lifestyle/personal content and Isha/spiritual content (e.g., `@withshambhavi`, `@saritaguptaaa`).
- **Rule:** **Only reels passing the verified filter conditions are credited**.
- **Requirement:** A reel must contain at least **one** matching allowed hashtag, mention, tagged user, or caption keyword.
- **Exclusion:** Personal reels (e.g., personal vlogs, algorithm tutorials, external travel, non-Isha content) are strictly excluded from both target month uploads and historical decay delta calculations.

---

## 2. Co-Author & Collaboration Logic

For all reels involving co-authors, collaborators, or multiple producers:

### A. Core Mathematical Formulation
1. **Participants Extraction:**
   $$\text{participants} = \text{Unique}\left(\{\text{owner\_username}\} \cup \text{coauthor\_producers}\right)$$
2. **Split Factor:**
   $$\text{split\_factor} = \max\left(1, \text{len}(\text{participants})\right)$$
3. **Divided Views per Participant:**
   $$\text{divided\_views} = \frac{\text{video\_play\_count}}{\text{split\_factor}}$$

### B. Ownership & Collaboration Attribution Scenarios
Whether a monitored channel is the **original publisher/owner** or an **invited collaborator/co-author**, every divided view is credited to that particular channel:

1. **Scenario 1: Monitored Channel is the Primary Owner**
   - If our monitored channel (e.g., `@with_shiva`) posts a reel and invites external collaborator(s), `@with_shiva` receives its divided views: $\frac{\text{views}}{\text{split\_factor}}$.
2. **Scenario 2: Monitored Channel is a Collaborator on Another Post**
   - If another creator (external or tracked) posts a reel and tags our monitored channel (e.g., `@with_shiva`) as a collaborator / co-author producer, the reel appears in the scraped data under our monitored channel's feed.
   - The divided views ($\frac{\text{views}}{\text{split\_factor}}$) **strictly go into our monitored channel** (`@with_shiva`).
3. **Scenario 3: Collaboration Between Two Monitored Channels in Our Database**
   - If **both** Channel A and Channel B exist in our database and collaborate on the same reel (e.g., 2 co-authors), **both channels receive their divided views independently**.
   - Channel A gets $50\%$ of the views credited to its monthly total.
   - Channel B gets $50\%$ of the views credited to its monthly total.
4. **Scenario 4: External Collaborator Participants**
   - If an external unmonitored account is a co-author, its divided share is discarded and not tracked. It does not diminish the tracked channels' rightful divided fractions.

### C. Channel Classification Enforcement on Collaborative Reels
- **If the participant is Dedicated:** Always receives its `divided_views` unconditionally (100% of all collaborative reels).
- **If the participant is In-House Influencer (IHI):** Receives its `divided_views` **ONLY IF** the reel matches the verified filter taxonomy. If the reel fails the filter, the IHI channel receives 0 views for that reel.

### D. Multi-Feed Scraper De-duplication Protection
- When Apify scrapes multiple channels, a collaborative reel may be scraped multiple times across different channels' feeds or scrape runs.
- **Rule:** In any calculation run, reels are strictly grouped by unique `post_id`.
- For any individual channel, a reel is processed **exactly once** using its latest/highest play count for that run. A reel is **never duplicated or double-counted** for the same channel.

---

## 3. Monthly Views Calculation Architecture (6-Month Decay Window + Target Month)

For any target calculation month $M$ (e.g., August or September 2026):
- **Snapshot 1 ($S1$):** Baseline scrape run at the beginning of Month $M$ (e.g., Run 89, 97, or 111).
- **Snapshot 2 ($S2$):** Post-month scrape run at the beginning of Month $M+1$ (e.g., Run 111 or 112).

### Standard Calculation Pipeline:
1. **Target Month New Uploads ($M$):**
   - For each reel published within Month $M$:
     $$\text{Views}_{M} = S2\text{ Views}$$
2. **Prior 6 Months Decay Window ($M-1$ down to $M-6$):**
   - Evaluated under the **6-Case Master Decay Specification** below.
3. **Total Monthly Metric:**
   $$\text{Total Monthly Views} = \sum \text{Views}_{M} + \sum \Delta_{\text{prior}}$$

---

### Master Decay & Missing Data Specification (Cases 1 to 6)

When comparing $S1$ (Baseline) and $S2$ (Post-Scrape) across the prior 6-month decay window:

#### Case 1: Partial Month Drop (The `@medicine_meets_yoga` Rule)
- **Condition:** Channel has reels present in both $S1$ and $S2$, but 1 or more older reels were dropped/missed in $S2$ due to an Apify pagination cutoff ($S1 > 0$, but $S2 = 0$).
- **Rule (Decay Growth Ratio):**
  1. Calculate the channel's organic growth rate ($g$) from all its **surviving reels** (reels present in both $S1$ and $S2$):
     $$g = \frac{\sum S2_{\text{surviving}} - \sum S1_{\text{surviving}}}{\sum S1_{\text{surviving}}}$$
  2. Impute the estimated views for each dropped reel:
     $$\Delta_{\text{dropped}} = S1 \times g$$
     $$S2_{\text{estimated}} = S1 \times (1 + g)$$
  3. The dropped reel receives its proportional organic decay growth instead of falsely being wiped out to 0.

#### Case 2: Total Channel Dropout (The `@isha.persian` Rule)
- **Condition:** The scraper failed completely for an entire channel in $S2$ (e.g., Instagram bot challenge / proxy block in < 20s), resulting in 0 reels scraped across all months ($S2 = 0$).
- **Rule (S1 History Average Normalization):**
  - Because $S2$ has 0 surviving reels, calculate the channel's monthly average using its available $S1$ history:
    $$\text{Credited Monthly Views} = \frac{\text{Total } S1 \text{ Prior Window Views}}{\text{Count of Active Months in } S1}$$
  - Accurately credits the channel with its typical monthly output (e.g., $\frac{1,069,428}{6} = 178,238\text{ views}$) rather than unfairly penalizing it with 0.0 views.

#### Case 3: Reel Deleted by Creator (Creator Action)
- **Condition:** A reel was present in $S1$, but the creator deleted or archived it on Instagram before $S2$.
- **Detection:** Surrounding reels published before and after this timestamp survive in $S2$, but this specific middle reel is absent.
- **Rule:**
  $$\Delta_{\text{deleted}} = 0.0$$
  - Zero growth is credited. Creators are never credited with decay growth on content they have permanently removed.

#### Case 4: Zero or Negative Growth on Surviving Reels ($g \le 0$)
- **Condition:** Surviving old reels gained 0 new views, or Instagram made a minor downward bot audit adjustment ($S2 \le S1$).
- **Rule:**
  $$g \le 0 \implies g = 0.0\%$$
  $$\Delta_{\text{dropped}} = 0.0$$
  - The Decay Protection Rule clamps growth at `0.0`. No negative views are deducted, and no fake growth is invented.

#### Case 5: Viral Spike / Outlier Handling (Growth Rate > 5%, 10%, 15%)
- **Condition:** One or more surviving reels experience an algorithmic viral explosion, causing the raw channel growth rate to spike (> 10%).
- **Rule (Two-Tier Viral Isolation):**
  1. **Viral Reel Itself:** Receives **100% full, uncapped credit** for its entire earned spike:
     $$\Delta_{\text{viral reel}} = S2_{\text{actual}} - S1_{\text{actual}}$$
  2. **Missing / Dropped Reels:** Do **not** inherit the viral multiplier. Instead, they use the **Median Reel Growth Rate** capped at a maximum of **10.0%**:
     $$g_{\text{impute}} = \min\Big(\text{Median}(g_1, g_2, \dots, g_n), \;\; 10.0\%\Big)$$
     $$\Delta_{\text{dropped}} = S1 \times g_{\text{impute}}$$
  - Prevents viral spikes on one post from inventing unearned views on missing posts.

#### Case 6: Newly Scraped Channel (No S1 Baseline — The `@transformwith_rd` Rule)
- **Condition:** A channel is added to the system and scraped for the very first time in $S2$ ($S1 = 0$).
- **The Problem:** Because $S1 = 0$, applying $\Delta = S2 - S1$ would treat all historical cumulative views as new growth in Month $M$, causing false inflation.
- **Rule (Dynamic Active Months Divisor):**
  1. Calculate the total cumulative views across the available scraped window in $S2$ (up to prior 6 months + target month):
     $$\text{Total Window Views} = \sum_{\text{available months}} S2\text{ Views}_m$$
  2. Dynamically determine the active months from the earliest scraped month to target month (inclusive):
     $$\text{Months Divisor} = \text{Earliest Scraped Month to Target Month}$$
  3. Divide total window views by the dynamic divisor:
     $$\text{Total Monthly Views} = \frac{\text{Total Window Views}}{\text{Months Divisor}}$$
  - Example: `@transformwith_rd` had 1,482,337 views over 7 months (March to Sept) $\to \frac{1,482,337}{7} = \mathbf{211,762.43\text{ views}}$.

---

### Quick Reference Matrix

| Case | Scenario | Surviving Reels Treatment | Dropped Reels ($S2=0$) Treatment |
| :---: | :--- | :---: | :---: |
| **Case 1** | Partial pagination drop | Actual growth ($S2 - S1$) | Imputed: $S1 \times g_{\text{channel}}$ |
| **Case 2** | Total channel crawl failure | None ($S2 = 0$) | Total Credit: $\frac{\text{Total } S1}{\text{Active Months in } S1}$ |
| **Case 3** | Reel deleted by creator | Actual growth ($S2 - S1$) | $\Delta = 0.0$ |
| **Case 4** | Zero / Negative growth | $\Delta = 0.0$ (clamped) | $\Delta = 0.0$ |
| **Case 5** | Viral spike on surviving reel | **100% uncapped spike views** | Imputed: $S1 \times \text{Median}(g)$, capped at 10% |
| **Case 6** | Newly added channel ($S1=0$) | Total Window Views | Total Credit: $\frac{\text{Total } S2}{\text{Active Months}}$ |

---

## 4. Scraper Constraints & Pagination Depth

### A. Results Limit
- **Default Limit:** Set to **4,000** posts per channel across:
  - `backend/services/apify/posts_runner.py`
  - `backend/services/scrape_service.py`
  - `frontend/src/pages/Scrape/index.tsx`
- **Why 4,000 is Mandatory:** Ultra high-volume channels (e.g., `@sadhguru.archives`) post hundreds of reels per month, reaching 2,100+ reels over a 6-month window. Setting the ceiling to 4,000 ensures no active channel has its catalog truncated, while the `onlyPostsNewerThan` date window keeps compute and costs bounded for lower volume channels.

### B. Date Range Reflection & Dynamic onlyPostsNewerThan
- When `date_from` is selected in a scrape, the backend automatically converts the date range into days (`onlyPostsNewerThan`) and forwards it dynamically to the Apify Instagram Actor.

### C. Skip Pinned Posts
- **Rule:** `skipPinnedPosts: True` is **strictly retained** in Apify's `run_input` across all posts scraping runs to prevent pinned posts from distorting chronologically bounded pagination.

### D. ID-First Pre-Scrape Verification & Live Handle Auto-Replacement
- **Mandatory Pre-Scrape Validation:** Before launching any posts scraping run, all profile handles in the target scrape list must be verified against their permanent numeric Instagram User IDs via the **"🔍 Check Instagram IDs"** function.
- **In-Place UI Textbox Auto-Replacement:** If any account has been renamed by its creator, the outdated handle is immediately replaced with the active live handle directly inside the **"Profiles To Scrape"** textarea.
- **Database Synchronization:** The live handle is simultaneously persisted to `scrape_profiles`, updated in `profiles`, and recorded in `profile_handle_history`.
- **Scrape Execution Guarantee:** When the operator subsequently clicks **"Scrape Now"** (or **"Start Scraping"**), the Apify Posts Actor runs strictly against verified live handles, eliminating HTTP 404 errors, timeouts, and false channel dropouts. *(See Section 10 for complete architectural specifications).*

---

## 5. Complete Allowed Mentions (`WISDOM_WARRIOR_ALLOWED_MENTIONS`)

Matching normalized handles (stripped `@`, case-insensitive):

1. `ishafoundation`
2. `adiyogi.official`
3. `sadhguru`
4. `sadhgurutamil`
5. `sadhgurutelugu`
6. `sadhguru.hindiofficial`
7. `sadhguru.malayalam`
8. `sadhguru_marathi_official`
9. `sadhgurubangla`
10. `sadhguru_kannada_official`
11. `withsadhguru`
12. `isha.foundation`
13. `lingabhairavi_for_ever`
14. `sadhguruconnect.delhi`
15. `sadhgurusharings_`
16. `sadhguruconnect.up`
17. `sadhguruconnect.lucknow`
18. `awakenedbysadhguru`
19. `sadhguru.sadashiv`
20. `sadhgurusays2us`
21. `isha.gramotsavam`
22. `sadhgurusgrace6`
23. `sadhguru.archives`
24. `sounds_of_isha`
25. `isha_usa`
26. `isha.life.india`
27. `lingabhairavi.nepal`
28. `dhyanalinga.official`
29. `ishasacredwalks`
30. `ishatamil_official`

---

## 6. Complete Allowed Tagged Users (`WISDOM_WARRIOR_ALLOWED_TAGGED_USERS`)

Matching tagged users in reel metadata (stripped `@`, case-insensitive):

1. `ishafoundation`
2. `adiyogi.official`
3. `sadhguru`
4. `sadhgurutamil`
5. `sadhgurutelugu`
6. `sadhguru.hindiofficial`
7. `sadhguru.malayalam`
8. `sadhguru_marathi_official`
9. `sadhgurubangla`
10. `sadhguru_kannada_official`
11. `withsadhguru`
12. `isha.foundation`
13. `lingabhairavi_for_ever`
14. `sadhguruconnect.delhi`
15. `sadhgurusharings_`
16. `sadhguruconnect.up`
17. `sadhguruconnect.lucknow`
18. `awakenedbysadhguru`
19. `sadhguru.sadashiv`
20. `sadhgurusays2us`
21. `isha.gramotsavam`
22. `sadhgurusgrace6`
23. `sadhguru.archives`
24. `sounds_of_isha`
25. `isha_usa`
26. `isha.life.india`
27. `lingabhairavi.nepal`
28. `dhyanalinga.official`
29. `ishasacredwalks`
30. `ishatamil_official`

---

## 7. Complete Allowed Hashtags (`WISDOM_WARRIOR_ALLOWED_HASHTAGS`)

Normalized match: lowercase, whitespace removed, leading `#` stripped.

### Core & Foundation:
- `#Sadhguru`
- `#Sadhgurujaggivasudev`
- `#Sadguru`
- `#Jaggi`
- `#Isha`
- `#Ishafoundation`
- `#Ishayoga`
- `#Ishayogacenter`
- `#Soundsofisha`
- `#Ishalife`
- `#Ishaashram`
- `#Ishaevents`
- `#Ishavolunteers`
- `#Ishakriya`
- `#Ashramlife`
- `#Lingaseva`
- `#Ishausa`
- `#Ishatamil`
- `#Ishalifeindia`
- `#Isha_foundation`
- `#Coimbatoreashram`
- `#Ishacrafts`

### Programs, Initiatives & Movements:
- `#Innerengineering`
- `#Innerengineeringonline`
- `#Iecompletion`
- `#Bhavaspandana`
- `#Shoonyameditation`
- `#Shoonya`
- `#Samyama`
- `#Sadhanapada`
- `#Shambhavimahamudra`
- `#Cauverycalling`
- `#Savesoil`
- `#Consciousplanet`
- `#Consciousliving`
- `#Consciousness`
- `#Conscious`
- `#Miracleofmind`
- `#Soilhealth`
- `#Climateaction`
- `#Sustainability`
- `#Savesoilmovement`
- `#Consciousplanetmovement`
- `#Innerengineeringretreat`
- `#Ishahealthsolutions`

### Consecrated Spaces, Deities & Sacred Events (Mandatory):
- `#Adiyogi`
- `#Adiyogishiva`
- `#Adhiyogi`
- `#Dhyanalinga`
- `#Dhyanalingatemple`
- `#Lingabhairavi`
- `#Bhairavi`
- `#Devi`
- `#Shiva`
- `#Shiv`
- `#Mahadev`
- `#Mahashivratri`
- `#Shivaratri`
- `#Gurupoornima`
- `#Gurupurnima`
- `#Rudraksha`
- `#Rudraksh`
- `#Kailash`
- `#Kailashwithsadhguru`
- `#Kailashwithsadhguru2026`
- `#Kailashyatra`
- `#Kailashmansarovar`
- `#Kashi`
- `#Sacredspaces`
- `#Lingabhairaviseva`
- `#Bhairaviyantra`
- `#Shivamantra`
- `#Shivashiva`
- `#Adiyogitemple`
- `#Adiyogi_statue`
- `#Adiyogistatue`
- `#Msrww26`
- `#Mahashivratri2026`
- `#Ishamahashivratri2026`
- `#Kalabhairava`
- `#Krishna`
- `#Shakti`
- `#Humansofisha`
- `#Sadhguruinlucknow`
- `#Ishahathayoga`
- `#Yogicharya`
- `#Ayurveda`
- `#Grace`
- `#Guru`
- `#Mysticsmusings`
- `#Sadhgurumargam`

### Practices & Classical Yoga:
- `#Yoga`
- `#Hathayoga`
- `#Classicalhathayoga`
- `#Kaalahathayoga`
- `#Suryakriya`
- `#Suryashakti`
- `#Angamardana`
- `#Bhutashuddhi`
- `#Upayoga`
- `#Yogasanas`
- `#Kriyayoga`
- `#Kriya`
- `#Asana`
- `#Mudra`
- `#Pranayama`
- `#Prana`
- `#Kundalini`
- `#Chakra`
- `#Meditation`
- `#Meditationpractice`
- `#Guidedmeditation`
- `#Yogapractice`
- `#Spiritualpractice`
- `#Dailysadhana`
- `#Sadhana`
- `#Energybody`
- `#Spirituality`
- `#Sadhguruquotes`
- `#Sadhguruwisdom`
- `#Sanatandharma`
- `#Omnamahshivaya`
- `#Yogi`
- `#Yogini`
- `#Yogis`
- `#Yogic`
- `#Yogicscience`
- `#Yogicdiet`
- `#Sattvicfood`
- `#Mantra`
- `#Satsang`
- `#Darshan`
- `#Samadhi`
- `#Mukti`
- `#Moksha`
- `#Vairagya`
- `#Bhakti`
- `#Karma`
- `#Shambho`
- `#Kalaripayattu`
- `#Dailyyoga`
- `#Yogaclasses`
- `#Travelingyogi`
- `#Dailymobility`
- `#Breathworkhealing`

### States of Being & Growth:
- `#Innerpeace`
- `#Bliss`
- `#Joyfulliving`
- `#Mindfulness`
- `#Selfawareness`
- `#Selfrealization`
- `#Innergrowth`
- `#Innertransformation`
- `#Spiritualawakening`
- `#Wellbeing`
- `#Awakening`
- `#Enlightenment`
- `#Transformation`
- `#Stillness`
- `#Silence`
- `#Devotion`
- `#Gratitude`
- `#Divineenergy`
- `#Presence`
- `#Awareness`
- `#Culture`
- `#Feminine`
- `#Spiritualjourney`
- `#Spiritualgrowth`
- `#Spiritualwisdom`
- `#Innerjourney`
- `#Innerwellbeing`
- `#Selfgrowth`
- `#Openingheart`
- `#Successmindset`

### Community, Events & Outreach:
- `#Ishagramotsavam`
- `#Ishagramotsavam2026`
- `#Gramotsavam`
- `#Sportingspiritofbharat`
- `#Ruralsports`
- `#Nepalflood`
- `#Nepalfloods`
- `#Nepalflashfloods`
- `#Nagapanchami`
- `#Sadhguruinmalaysia2026`

### Additional High-Frequency Hashtags (Run 113):
- `#Sadhgurudeutsch`
- `#Sadhgurutalks`
- `#Sadhguruinjaipur`
- `#Sadhgurudarshan`
- `#Sadhguruexclusive`
- `#Sadhgurusannidhi`
- `#Satsangwithsadhguru`
- `#Sadhgurugurukulam`
- `#Sadhguruespañol`
- `#Sadhguruvideos`
- `#Shambhavi`
- `#Shivanga`
- `#Shivangasadhana`
- `#Bhairavisadhana`
- `#Shaktichalanakriya`
- `#Gurupooja`
- `#Lifeatisha`
- `#Ishavolunteer`
- `#Yogavani`
- `#Consecration`
- `#Lingabhairavidevi`
- `#Aumnamahshivaya`
- `#Poweredbyadiyogi`
- `#Lordshiva`
- `#Kalbhairav`
- `#Mahashivaratri`

### Regional & Multi-language Handles:
- `#Sadhguru360`
- `#Sadhgurulatest`
- `#Sadhgurutamil`
- `#Sadhgurutelugu`
- `#Sadhguruhindi`
- `#Sadhgurukannada`
- `#Sadhgurumarathi`
- `#Sadhgurumalayalam`
- `#Sadhgurubangla`
- `#ஈஷா`

---

## 8. Complete Allowed Caption Keywords (`WISDOM_WARRIOR_ALLOWED_CAPTION_KEYWORDS`)

Substring match: case-insensitive, checked against full reel caption.

### Foundation & Core:
- `Isha`
- `Ishafoundation`
- `Isha Foundation`
- `Ishayoga`
- `Isha Yoga`
- `Ishayogacenter`
- `Isha Yoga Center`
- `Sounds of Isha`
- `Soundsofisha`
- `Isha Volunteers`
- `Isha Life`
- `Isha Ashram`
- `Isha Events`
- `Sacred Spaces`
- `Ashram Life`
- `Coimbatore Ashram`
- `Linga Seva`
- `Kala Bhairava`
- `Kalabhairava`
- `Humans of Isha`
- `Guru Purnima`
- `Isha Hatha Yoga`
- `Shakti`
- `Ayurveda`

### Sadhguru & Wisdom:
- `Sadhguru`
- `Sadguru`
- `Sadhgurujaggivasudev`
- `Sadhguru Jaggi Vasudev`
- `Jaggi`
- `Sadhguru Quotes`
- `Sadhguruquotes`
- `Sadhguru Wisdom`
- `Sadhguruwisdom`
- `Sadhguru Latest`
- `Sadhguru 360`

### Programs, Initiatives & Movements:
- `Inner Engineering`
- `Innerengineering`
- `Inner Engineering Online`
- `IE Completion`
- `Bhava Spandana`
- `Bhavaspandana`
- `Shoonya Meditation`
- `Shoonyameditation`
- `Shoonya`
- `Samyama`
- `Sadhanapada`
- `Shambhavi Mahamudra`
- `Isha Kriya`
- `Chith Shakti`
- `Cauvery Calling`
- `Cauverycalling`
- `Save Soil`
- `Savesoil`
- `Conscious Planet`
- `Consciousplanet`
- `Conscious Living`
- `Consciousliving`
- `Consciousness`
- `Conscious`
- `Miracle of Mind`
- `Miracleofmind`

### Consecrated Spaces, Deities & Events:
- `Adiyogi`
- `Adiyogi Shiva`
- `Adiyogishiva`
- `Dhyanalinga`
- `Linga Bhairavi`
- `Lingabhairavi`
- `Bhairavi`
- `Bhairavi Stuti`
- `Linga Bhairavi Stuti`
- `Bhairavi Utsav`
- `Bhairavi Yantra`
- `Devi`
- `Shiva`
- `Mahadev`
- `Mahashivratri`
- `Shivaratri`
- `Guru Poornima`
- `Rudraksha`
- `Kashi Yatra`
- `Kailash Manasarovar`
- `Kailash with Sadhguru`
- `Kailash Yatra`
- `Kailash Mansarovar`
- `Divine Energy`
- `Sanatan Dharma`
- `Om Namah Shivaya`
- `Naga Panchami`
- `Nepal Flood`
- `Nepal Floods`
- `Nepalflood`
- `Nepalfloods`

### Classical Hatha Yoga & Practices:
- `Yoga`
- `Hatha Yoga`
- `Hathayoga`
- `Classical Hatha Yoga`
- `Surya Kriya`
- `Surya Shakti`
- `Angamardana`
- `Bhuta Shuddhi`
- `Upa Yoga`
- `Yogasanas`
- `Kriya Yoga`
- `Kriyayoga`
- `Kriya`
- `Asana`
- `Mudra`
- `Pranayama`
- `Prana`
- `Kundalini`
- `Chakra`
- `Meditation`
- `Meditation Practice`
- `Guided Meditation`
- `Yoga Practice`
- `Spiritual Practice`
- `Daily Sadhana`
- `Sadhana`
- `Energy Body`
- `Spirituality`
- `Yogic Science`
- `Yogic Diet`
- `Sattvic Food`
- `Shambho`
- `Kalaripayattu`
- `Daily Yoga`
- `Mantra`
- `Satsang`
- `Darshan`
- `Samadhi`
- `Mukti`
- `Moksha`
- `Vairagya`
- `Bhakti`
- `Consecrated`

### States of Being & Growth:
- `Inner Peace`
- `Peace of Mind`
- `Inner Growth`
- `Inner Transformation`
- `Spiritual Awakening`
- `Self Realization`
- `Inner Wellbeing`
- `Higher Self`
- `Bliss`
- `Joyful Living`
- `Mindfulness`
- `Self Awareness`
- `Awakening`
- `Enlightenment`
- `Transformation`
- `Stillness`
- `Silence`
- `Devotion`
- `Gratitude`
- `Presence`
- `Awareness`
- `Culture`
- `Feminine`
- `Spiritual Journey`
- `Spiritual Growth`
- `Spiritual Wisdom`
- `Self Growth`
- `Opening Heart`

### Outreach & Events:
- `Ishagramotsavam`
- `Gramotsavam`
- `Sporting Spirit of Bharat`
- `Rural Sports`

### Additional High-Frequency Caption Keywords (Run 113):
- `Inner Engineer`
- `Shambhavi`
- `Sannidhi`
- `Sadhguru Sannidhi`
- `Gurukulam`
- `Sadhguru Gurukulam`
- `Shivanga`
- `Shivanga Sadhana`
- `Isha Gramotsavam`
- `Consecration`
- `Consecrated Space`
- `Isha Volunteer`
- `Bhairavi Sadhana`
- `Guru Pooja`
- `Guru Puja`
- `Shakti Chalana Kriya`
- `Shaktichalana`
- `Hatha Yoga Teacher`
- `Aum Namah Shivaya`

### Native Regional Language Scripts:
- **Tamil:** `ஈஷா`, `சத்குரு`
- **Hindi / Sanskrit:** `ईशा`, `सद्गुरु`, `महादेव`, `शिव`, `देवी`
- **Telugu:** `ఇషా`, `సద్గురు`
- **Kannada:** `ಇಶಾ`, `ಸದ್ಗುರು`
- **Malayalam:** `ഇഷ`, `സദ്‍ഗുരു`

---

## 9. Code Implementation References

| Component | File Path | Role |
| :--- | :--- | :--- |
| **Filtered Monthly Views** | [`backend/repositories/analytics_repo.py`](file:///Users/sadhguruwisdomwarrior/.gemini/antigravity/scratch/WisdomWarriors/backend/repositories/analytics_repo.py) | `get_wisdom_warriors_monthly_views_filtered`: Dedicated gets all reels, IHI gets filtered reels. Enforces co-author splitting and post deduplication. |
| **Micro Units Calculator** | [`backend/services/monthly_calculation_service.py`](file:///Users/sadhguruwisdomwarrior/.gemini/antigravity/scratch/WisdomWarriors/backend/services/monthly_calculation_service.py) | `calculate_monthly_metrics`: Enforces Dedicated (all) vs IHI (filtered) across prior 6 months and target month, with dynamic active month normalization. |
| **Apify Posts Runner** | [`backend/services/apify/posts_runner.py`](file:///Users/sadhguruwisdomwarrior/.gemini/antigravity/scratch/WisdomWarriors/backend/services/apify/posts_runner.py) | Default 4,000 limit and dynamic date range conversion for Apify actor. |
| **Scrape Service** | [`backend/services/scrape_service.py`](file:///Users/sadhguruwisdomwarrior/.gemini/antigravity/scratch/WisdomWarriors/backend/services/scrape_service.py) | Handles background scrape tasks with 4,000 post depth. |
| **Scrape Frontend UI** | [`frontend/src/pages/Scrape/index.tsx`](file:///Users/sadhguruwisdomwarrior/.gemini/antigravity/scratch/WisdomWarriors/frontend/src/pages/Scrape/index.tsx) | Default 4,000 limit input in web form, in-place handle verification & auto-replacement. |
| **Tagged Group Dictionary** | [`backend/repositories/post_repo.py`](file:///Users/sadhguruwisdomwarrior/.gemini/antigravity/scratch/WisdomWarriors/backend/repositories/post_repo.py) | Master dictionary terms for tag groups. |
| **Handle Validation Service** | [`backend/services/handle_validation_service.py`](file:///Users/sadhguruwisdomwarrior/.gemini/antigravity/scratch/WisdomWarriors/backend/services/handle_validation_service.py) | Two-tier ID verification (DB -> Apify Actor dSCLg0C3YEZ83HzYX), handle renaming detection, and database sync. |
| **Profile Repository** | [`backend/repositories/profile_repo.py`](file:///Users/sadhguruwisdomwarrior/.gemini/antigravity/scratch/WisdomWarriors/backend/repositories/profile_repo.py) | Historical handle tracking and query resolution via permanent numeric Instagram IDs. |
| **Google Sheets Sync Service** | [`backend/services/google_sheets_sync_service.py`](file:///Users/sadhguruwisdomwarrior/.gemini/antigravity/scratch/WisdomWarriors/backend/services/google_sheets_sync_service.py) | Parses all 6 Dedicated & IHI Master tabs (`Grades A–E` & `Inactive`), checks `scrape_profiles` for tracked status, normalizes grade/category, verifies new channels via Apify (`dSCLg0C3YEZ83HzYX`), and imports selected channels with numeric IDs. |
| **Google Sheets Sync UI** | [`frontend/src/pages/WisdomWarriors/GoogleSheetSyncModal.tsx`](file:///Users/sadhguruwisdomwarrior/.gemini/antigravity/scratch/WisdomWarriors/frontend/src/pages/WisdomWarriors/GoogleSheetSyncModal.tsx) | Displays categorized sync preview tabs across all Dedicated and IHI grades (`New Channels`, `Handle Changed`, `Broken / Deleted`, `Already Tracked`), supports mobile scrolling, forwards stored Apify token, and submits selected new channels. |
| **Micro Units API & Auto-Sync** | [`backend/routers/micro_units.py`](file:///Users/sadhguruwisdomwarrior/.gemini/antigravity/scratch/WisdomWarriors/backend/routers/micro_units.py) | Persists IG & YT handle/title updates on load and via `POST /refresh-handles`, schedules 6h background IG refresh, and excludes assigned channels across all units (`exclude_assigned=true`). |
| **Micro Unit Channel Model** | [`backend/models/micro_unit_channel.py`](file:///Users/sadhguruwisdomwarrior/.gemini/antigravity/scratch/WisdomWarriors/backend/models/micro_unit_channel.py) | Stores permanent channel identifiers alongside `channel_title` and `channel_handle` (`@handle`). |
| **YouTube Read Service** | [`backend/services/youtube_read_service.py`](file:///Users/sadhguruwisdomwarrior/.gemini/antigravity/scratch/WisdomWarriors/backend/services/youtube_read_service.py) | Reads live YouTube `title` and `custom_url` (`@handle`) for Wisdom Warriors Micro Units. |
| **Micro Units Channels Modal** | [`frontend/src/pages/MicroUnits/ManageChannelsModal.tsx`](file:///Users/sadhguruwisdomwarrior/.gemini/antigravity/scratch/WisdomWarriors/frontend/src/pages/MicroUnits/ManageChannelsModal.tsx) | Live filtered search picker showing only matching channels unassigned across all Micro Units, plus unit-level `Refresh Handles`. |
| **Micro Units Dashboard UI** | [`frontend/src/pages/MicroUnits/PocDashboardView.tsx`](file:///Users/sadhguruwisdomwarrior/.gemini/antigravity/scratch/WisdomWarriors/frontend/src/pages/MicroUnits/PocDashboardView.tsx) | Displays IG `@handle` and YT `title` + `(@handle)` with live `urlHelpers.ts` links, `Refresh Handles` action, and mobile card view (`md:hidden`). |
| **Responsive App Shell** | [`frontend/src/App.tsx`](file:///Users/sadhguruwisdomwarrior/.gemini/antigravity/scratch/WisdomWarriors/frontend/src/App.tsx) | Responsive mobile top bar, slide-out navigation drawer (`< md`), and collapsible mobile Snapshot Filters. |
| **Standalone YT Server/UI** | `SadhguruWisdomWarriors_server/src/controllers/microUnitController.js`, `SadhguruWisdomWarriors_frontend/src/pages/MicroUnitsPage.jsx` | Includes `customUrl` in `LIST_CHANNEL_SELECT` and renders YouTube `title` + `(@handle)` in Micro Units chips and picker. |

---

## 10. ID-First Handle Verification & Renaming Protection Architecture

> [!IMPORTANT]
> **PERMANENT INVIOLABILITY RULE:**  
> Handles must be verified against their **permanent numeric Instagram User ID** before scraping. Under no circumstances should an outdated handle cause a 404 scraper failure, timeout, or false channel dropout.

### A. The Challenge: Handle Renaming vs. Scraper Dropout
Creators frequently update or rebrand their Instagram username handles (e.g., `@sadhguru.sannidhi` $\to$ `@sadhgurusannidhi.online`, or `@inner_peace_sg_112` $\to$ `@goutams.sg`).
- **The Problem:** The Apify Posts Scraper targets URLs constructed from username strings (`instagram.com/<username>`). When a creator renames their handle, Instagram returns an HTTP 404 / empty profile in < 15 seconds.
- **The Impact on Decay Calculations:** In historical 6-month decay calculations (Section 3), an HTTP 404 causes the scraper to return 0 reels for $S2$, triggering a false channel dropout (Case 2) or wiping out historical performance.

### B. Core Mathematical & Identity Formulation
While Instagram usernames are mutable strings, every creator's underlying numeric Instagram User ID (`instagram_id` / `profiles.id`, e.g. `49563496043`, `78902323459`) is **immutable and permanent**.
1. **Immutable Identity Key:**
   $$\text{Creator Identity} \equiv \text{Numeric Instagram ID}$$
2. **Handle Resolution at Time $t$:**
   $$H(t) = \text{Lookup}(\text{Instagram ID}, t)$$
3. **Renaming Detection Condition:**
   $$\text{If } H_{\text{submitted}} \neq H(t) \implies \text{Trigger In-Place Handle Auto-Replacement}$$

### C. Operational Two-Step Workflow

#### Step 1: Pre-Scrape Verification ("🔍 Check Instagram IDs")
1. **User Action:** The operator reviews or enters handles in the **"Profiles To Scrape"** textarea on the Scrape page (`/scrape`) and clicks **"🔍 Check Instagram IDs"**.
2. **Database Lookup First:**
   - The system checks `profiles` and `profile_handle_history` for existing records matching each normalized handle.
   - If found with an existing numeric ID, it retrieves the current known live username.
3. **Apify Profile Actor Verification (`dSCLg0C3YEZ83HzYX`):**
   - For unresolved handles or accounts requiring validation, queries the Instagram Profile Scraper.
   - Obtains the verified numeric `instagram_id` and the latest live `username`.
4. **In-Place UI Textbox Auto-Replacement:**
   - For every renamed account detected, the frontend **immediately replaces the old handle with the current live handle inside the "Profiles To Scrape" textarea**.
   - The user sees the live handle immediately on screen without manual editing.
   - An emerald banner confirms the exact updates:
     `✅ Successfully verified! X handle(s) were replaced with their current live username in the list and database.`
5. **Database Auto-Persistence:**
   - The updated handle list is automatically saved to `scrape_profiles`.
   - The new handle is updated in `profiles`.
   - The rename event is logged into `profile_handle_history` (`profile_id`, `old_handle`, `new_handle`, timestamp) for permanent audit tracking.

#### Step 2: Live Posts Scraping Execution ("Scrape Now")
1. **User Action:** The operator clicks **"Scrape Now"** (or **"Start Scraping"**).
2. **Guaranteed Live Dispatch:**
   - Because Step 1 replaced all renamed handles, the Apify Posts Actor (`xMc5Ga1oCONPmWJIa`) receives 100% active, live handles.
   - Prevents 404 errors, avoids Apify actor retries, and captures all new uploads and decay window posts seamlessly.

### D. Historical Decay & Micro Units Continuity
- Because post records in `post_snapshots` and calculations in `monthly_calculation_service.py` map through historical handle aliases in `profile_handle_history`, historical reels remain attributed to the channel under its new handle.
- This guarantees zero missing decay views and zero unearned penalties across all 6 decay cases.

---

## 11. Google Sheets Sync & Link Verification Rules

> [!IMPORTANT]
> **PERMANENT INVIOLABILITY RULE:**  
> Google Sheets channel sync must **never** falsely mark valid active Instagram profiles as deleted or blocked. Unauthenticated Instagram web API calls and static creator handle blacklists are strictly prohibited.

### A. Multi-Tab Sheet Coverage, Multi-Link Scanning & Strict Profile Extraction (`LINK_INVALID`)
- **All 6 Grade Tabs for Both Databases:** Both Dedicated Master (`DEDICATED_TABS`) and IHI Master (`IHI_TABS`) must scan all 6 tabs: `Grade A`, `Grade B`, `Grade C`, `Grade D`, `Grade E`, and `Inactive` (`GoogleSheetSyncModal.tsx` renders all grade tabs for both sources).
- **Position-Independent Multi-Link Extraction:** Scans every cell in each row regardless of column shifts and extracts multiple Instagram links in the same cell (e.g., when a creator lists two Instagram profiles alongside YouTube or Twitter/X links), supporting both `www.instagram.com` and `m.instagram.com` URLs.
- **Profile URLs Only:** Only Instagram profile URLs (`https://www.instagram.com/<username>/`) or explicit `@handle` references pass extraction into channel handles (`is_valid_ig_handle`).
- **Non-Profile URLs Rejected:** Individual Instagram Post (`/p/...`), Reel (`/reel/...`), TV (`/tv/...`), and Story (`/stories/...`) URLs cannot resolve directly to a channel handle during CSV parsing and are classified as **`Link Invalid`** (`LINK_INVALID`) until replaced with a valid profile link in the sheet.

### B. Tracked Status Against `scrape_profiles` & Constraint Normalization
- **Track Check Uses `scrape_profiles`, Not `profiles` History:** Before and after external verification, a channel must ONLY be classified as **`Already Tracked`** (`ALREADY_TRACKED`) or **`Handle Changed`** (`HANDLE_CHANGED`) if it actually exists in `scrape_profiles` (matched by `username` or permanent numeric `instagram_id` / `instagram_user_id` or linked profile). Profiles cached in `profiles` or `profile_handle_history` from collaborations or lookups that are absent from `scrape_profiles` must remain eligible as **`New Channel`** (`can_add = True`).
- **Grade & Category Constraint Normalization:** Both `analyze_google_sheets` and `apply_google_sheets_sync` normalize `grade` strictly to `{"A", "B", "C", "D", "E", "Inactive"}` (`normalize_valid_grade`, falling back to the tab's grade) and `category` to `{"Dedicated", "In-house influencer"}` (`normalize_valid_category`). Shifted rows containing URLs or arbitrary text in a grade column must never trigger `scrape_profiles_grade_check` database errors.
- **Numeric ID Persistence on Sync Apply:** Newly created `ScrapeProfile` rows automatically resolve and store numeric `instagram_id` and `instagram_user_id` via `profile_repo.resolve_ig_identity` when already known.

### C. Apify Live Verification for New Channels (No `web_profile_info` or Static Blacklists)
- **Prohibited Endpoint:** Unauthenticated requests to `https://www.instagram.com/api/v1/users/web_profile_info/` return `HTTP 404` for all Instagram accounts and must **never** be used.
- **No Static Blacklists:** Real creator handles must **never** be hardcoded in a static deleted-handle set (`VERIFIED_DELETED_OR_INVALID` removed; only non-handle words belong in `INVALID_TERMS`).
- **Apify Verification:** When an Apify token is available (from backend `APIFY_TOKEN` or `localStorage["wisdom-warriors.apify-token"]` sent by the UI), untracked handles are verified via Apify Profile Actor (`dSCLg0C3YEZ83HzYX`).
  - Returns **`New Channel`** (`NEW_CHANNEL`, `can_add = True`) when Apify returns a valid numeric `id` and `username` (or **`Handle Changed`** / **`Already Tracked`** if that `id` matches an existing tracked profile in `scrape_profiles`).
  - Returns **`Channel Deleted / Not Found`** (`CHANNEL_DELETED`) **only** if the Apify actor run finishes with `status == "SUCCEEDED"` and explicitly returns an error or omits that handle.

### D. Zero-False-Deletion Fallback (`New Channel (Unverified)`)
- If no Apify token is configured or the Apify check fails or times out, syntax-valid Instagram profile links fall back cleanly to **`New Channel (Unverified)`** (`NEW_CHANNEL`, `can_add = True`) instead of `Channel Deleted / Not Found`.
- Operators can still select and import those channels into `scrape_profiles` and verify their permanent numeric IDs on the Scrape page via **"🔍 Check Instagram IDs"** before running a posts scrape.

---

## 12. Micro Units Cross-Platform Handle Sync & Channel Picker Rules

> [!IMPORTANT]
> **PERMANENT IDENTITY & SYNC RULE:**  
> Micro Units (`micro_unit_channels`) must anchor Instagram channels to permanent numeric IG user IDs (`instagram_id`) and YouTube channels to permanent `UC...` channel IDs (`youtube_channel_id`), never storing `scrape_profiles.id` or handle text as a permanent IG ID.

### A. Permanent Identity & Cross-App Display
- **Instagram (`micro_unit_channels`):** Must validate/store numeric `instagram_id` (`is_numeric_ig_id`: digits only, ≥ 6 characters) and store `@handle` in `channel_handle`. Clickable links use `getInstagramUrl(username)`.
- **YouTube (`micro_unit_channels` + Standalone App):**
  - Combined Wisdom Warriors app stores permanent `UC...` IDs, syncs live `title` and `custom_url` (`@handle`) into `channel_title` and `channel_handle`, and builds links via `getYoutubeUrl(channelId, channel_handle)` (`youtube.com/@handle` when available).
  - Standalone YouTube app (`SadhguruWisdomWarriors_server` / `SadhguruWisdomWarriors_frontend`) includes `customUrl: true` in `LIST_CHANNEL_SELECT` and displays `title` alongside `customUrl` in Micro Units channel chips and pickers.

### B. Automatic, Background & On-Demand Live Handle Refresh (`force_live`)
- **On-Load DB + YouTube Sync:** `GET /api/micro-units` and `GET /api/micro-units/{id}/dashboard` persist any handle/title updates from `profiles`, `profile_handle_history`, and live YouTube metadata into `micro_unit_channels` automatically.
- **Background Stale IG Check (6-Hour Cooldown):** When loading Micro Units or a Unit Dashboard with `APIFY_TOKEN` configured, any IG channel whose `profiles.last_updated_at` is older than 6 hours (or lacks a numeric ID) triggers a non-blocking background Apify refresh (throttled per scope by a 6-hour cooldown).
- **Live Numeric-ID Refresh (`POST /api/micro-units/refresh-handles` & `force_live=true`):**
  - Live refresh bypasses the `profiles` DB cache (`force_live=True` in `validate_and_resolve_handles`) and queries Apify by permanent numeric `instagram_id` (falling back to last known username if needed), so renamed Instagram accounts resolve even after their old `@username` stops working.
  - Renames cascade across `profiles`, `profile_handle_history`, `scrape_profiles`, `micro_unit_channels`, and `monthly_channel_metrics` via `profile_repo.sync_channel_handles_by_identity`.
  - In `monthly_calculation_service.py`, Micro Units monthly view calculations resolve every Instagram channel through its permanent numeric `instagram_id` + all historical aliases in `profile_handle_history` (`alias_to_canons` / `seen_canons`), aggregating `S1` and `S2` views seamlessly across handle renames without double-counting.
- **Legacy Stub Merging & Clean History:** `profile_repo.upsert_profile` releases/merges legacy non-numeric `profiles` rows holding the same `username` (`posts`, `profile_snapshots`, `profile_handle_history`) into the canonical numeric ID row to prevent `profiles_username_key` violations, and `record_handle_history` ignores numeric ID strings.

### C. Edit Creators & Channels Picker (`ManageChannelsModal`)
- **Cross-Unit Unassigned Exclusion:** `GET /api/micro-units/profiles` and `GET /api/micro-units/youtube-channels` exclude channels already assigned to **any** Micro Unit by default (`exclude_assigned=true`), matching across numeric IDs, historical handle aliases, and YouTube `UC...`/`@handle` keys so both Admins and POCs only see unassigned channels.
- **Live Filtered Search List:** Both Instagram and YouTube channel pickers hide the full channel list when the search bar is empty and show a clickable filtered list of **only** matching unassigned channels as the user types.

---

## 13. Mobile-Responsive Web UI Rules (`WisdomWarriors/frontend`)

- **Mobile Navigation Shell ([`App.tsx`](file:///Users/sadhguruwisdomwarrior/.gemini/antigravity/scratch/WisdomWarriors/frontend/src/App.tsx)):** Desktop sidebar (`w-60`) hides below `md` (`hidden md:flex`) and becomes a sticky mobile top bar (`MobileTopBar`) with a slide-over drawer (`md:hidden`) that closes automatically on route navigation. Global Admin snapshot/date filters collapse behind a `Snapshot Filters` toggle on small screens.
- **Responsive Views & Tables:** Micro Units Dashboard ([`PocDashboardView.tsx`](file:///Users/sadhguruwisdomwarrior/.gemini/antigravity/scratch/WisdomWarriors/frontend/src/pages/MicroUnits/PocDashboardView.tsx)) and Wisdom Warriors list ([`WisdomWarriors/index.tsx`](file:///Users/sadhguruwisdomwarrior/.gemini/antigravity/scratch/WisdomWarriors/frontend/src/pages/WisdomWarriors/index.tsx)) render stacked mobile card views (`md:hidden`) while preserving full tables on `md+` screens; sync modals ([`GoogleSheetSyncModal.tsx`](file:///Users/sadhguruwisdomwarrior/.gemini/antigravity/scratch/WisdomWarriors/frontend/src/pages/WisdomWarriors/GoogleSheetSyncModal.tsx)) and data tables wrap wide tables in `overflow-x-auto` with mobile-friendly spacing.

---

## 14. Hosting, Deployment, Database & RBAC Architecture

### A. Repositories & Auto-Deploy Targets
Pushing commits to `main` automatically triggers DigitalOcean and Vercel builds/deployments:
- **Combined Wisdom Warriors App (`sadhguruwisdomwarriors/WisdomWarriors`, branch `main`):**
  - Local path: `/Users/sadhguruwisdomwarrior/.gemini/antigravity/scratch/WisdomWarriors`
  - Frontend (Vercel): `https://wisdom-warriors.vercel.app` (`frontend/`)
  - Backend (DigitalOcean FastAPI): `https://insta-app-srsm7.ondigitalocean.app` (`backend/`)
- **Standalone YouTube App (branch `main`):**
  - Backend (`IshaProjects/SadhguruWisdomWarriors_server`): `https://seahorse-app-odhgd.ondigitalocean.app` (local: `/Users/sadhguruwisdomwarrior/.gemini/antigravity/scratch/SadhguruWisdomWarriors_server`)
  - Frontend (`IshaProjects/SadhguruWisdomWarriors`): `https://sadhguru-wisdom-warriors-mu.vercel.app` (local: `/Users/sadhguruwisdomwarrior/.gemini/antigravity/scratch/SadhguruWisdomWarriors_frontend`)

### B. Database Topology & Schema Conventions
- **Primary Database (Supabase PostgreSQL):** Stores `profiles`, `profile_handle_history`, `scrape_profiles`, `scrape_runs`, `post_snapshots`, `profile_snapshots`, `micro_units`, `micro_unit_creators`, `micro_unit_channels`, `monthly_channel_metrics`, and `users`.
  - When connecting with `asyncpg` via Supabase transaction pooler (port `6543`), use `statement_cache_size=0`; keep session pooler connections (port `5432`) short to avoid `EMAXCONNSESSION`.
- **YouTube Database (Secondary Supabase PostgreSQL + REST Fallback):** Read via `youtube_database_url` (port `6543`) or `youtube_supabase_url` REST API (`backend/services/youtube_read_service.py`) to fetch YouTube channels (`title`, `custom_url`) and compute dynamic monthly YouTube views/video counts.
- **`micro_unit_channels` Column Conventions:**
  - `platform`: `"INSTAGRAM"` or `"YOUTUBE"`.
  - `instagram_id`: Numeric IG user ID (for Instagram) OR `UC...` YouTube channel ID (for YouTube).
  - `username`: Current IG handle (no `@`, for Instagram) OR `UC...` YouTube channel ID (for YouTube).
  - `channel_title`: `@handle` (for Instagram) OR live YouTube channel title (for YouTube).
  - `channel_handle`: `@handle` for both Instagram and YouTube (`custom_url`).

### C. Google Sheets Configuration (`google_sheets_sync_service.py`)
- **Dedicated Master Sheet:** `DEDICATED_SPREADSHEET_ID = "1rF7tGOjn5gdEWnn3DEwao51wPvDIf2xLgD_WJk47xA0"` (`Grade A` gid `0`, `Grade B` `1853726635`, `Grade C` `690782911`, `Grade D` `859249885`, `Grade E` `200360753`, `Inactive` `157504391`).
- **IHI Master Sheet:** `IHI_SPREADSHEET_ID = "1J027IUUkk6wWvbactK6qgRwYUWoEafIxIScQwiDq1BU"` (`Grade A` gid `397885559`, `Grade B` `1717587509`, `Grade C` `1113373526`, `Grade D` `1151599086`, `Grade E` `1769283056`, `Inactive` `1922340728`).

### D. Roles & Micro Units RBAC (`App.tsx` & `micro_units.py`)
- **`ADMIN`:** Full access to Dashboard, Wisdom Warriors, Micro Units, Profiles, Posts, AI Chat, Scrapers, Compare Runs, and Schedules.
- **`MU_LEAD`:** Scoped to Micro Units (`/micro-units`, `/micro-units/:id`) with unit management, creation/deletion, and POC approval permissions (`require_admin_or_mu_lead`).
- **`POC`:** Scoped strictly to their assigned Micro Unit (`/micro-units`, `/micro-units/:id`, enforced via `check_unit_access`).

### E. Build & Verification Notes
- Frontend check: `npm --prefix frontend run build` (`tsc -b && vite build`).
- Backend syntax check: `python3 -m py_compile ...`.
- Avoid staging untracked local report scripts (`generate_*.py`) or generated `.xlsx`/`.pptx`/`.pdf` exports when committing code changes.
