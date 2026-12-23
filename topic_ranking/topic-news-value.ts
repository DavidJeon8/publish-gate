/** Metadata-only editorial assessment. Not a source fact-check or content recommendation. */
export type TopicNewsValue = {
  grade: "A" | "B1" | "B2" | "C";
  rule: string;
  reason: string;
  basis: "title_summary" | "title_only";
  provisional: true;
  method: "metadata_rules_v1";
};
export const TOPIC_RANKING_POLICY = "topic_fit_official_value_v6" as const;
export const newsValueLevel = (value: TopicNewsValue) => value.grade === "A" ? 3 : value.grade === "C" ? 1 : 2;
export const newsCoverageBand = (count: number) => count <= 1 ? 0 : count <= 3 ? 1 : 2;

export function assessTopicNewsValue(item: { title: string; summary?: string; official?: boolean; officialAccount?: string }): TopicNewsValue {
  const title = item.title.normalize("NFKC").replace(/<[^>]*>/g, " ");
  const summary = (item.summary ?? "").normalize("NFKC").replace(/<[^>]*>/g, " ");
  const text = `${title} ${summary}`;
  const decision = (grade: TopicNewsValue["grade"], rule: string, reason: string): TopicNewsValue => ({
    grade, rule, reason, basis: summary.trim() ? "title_summary" : "title_only", provisional: true, method: "metadata_rules_v1",
  });
  if (item.officialAccount &&
      /^.{1,75}\(@[a-z0-9_.]+\)\s+(?:makes|uses|builds|creates|runs|made|built)\b/i.test(title) &&
      /\b(?:his|her|their)\b/i.test(summary)) {
    return decision("C", "customer_spotlight", "공식 계정의 고객 활용 사례로, 함께 적힌 기존 이용 안내는 신규 발표로 집계하지 않았습니다.");
  }
  // Format/intent, not the publisher's name or marketing adjectives, identifies reference material.
  if (/\b(?:how to|full guide|tutorial|pricing compared|hands.on|review|interview|podcast|can.t live without|made me|saved my|good riddance|proves you|what .{2,60}mean|outlook|forecast)\b|(?:^|\s)(?:\d+\s+)?best\b|사용기|비교\s*(?:글|분석)|가이드|튜토리얼|\[.*(?:트렌드|칼럼|기고|오피니언|리더스).*\]|표창|수상|전략기업.*선정|내년.*전망|향후.*(?:전망|지속)|낙관.*비관|시대.*출발점|['’”"]?로\s*규정/i.test(title)
    || /\b(?:on [A-Z][A-Za-z]+, we unpacked|today, i.m talking|welcome to installer|your guide to the best)\b/i.test(summary)) {
    return decision("C", "reference_format", "사용기·방법·비교·의견·전망 등 참고 정보로 분류했습니다.");
  }
  if (/\b(?:discount|deal|sale)\b|\$\d+ off|할인/i.test(title) && !/\b(?:subscription|api|pricing policy|plan price)\b|요금제|이용료\s*정책/i.test(title)) {
    return decision("C", "temporary_promotion", "일시적 할인·판촉이며 지속적인 이용 요금 정책 변경과 구분했습니다.");
  }
  if (/\b(?:CFO|CEO|executive)\b.{0,60}\b(?:leaving|hired|recruited|spy|appointed)\b|영입|선임|퇴사|첩보|의혹/i.test(title)) {
    return decision("B2", "personnel_or_allegation", "인사·의혹 보도이며 사용자 기능·이용 조건 변경이 명시되지 않았습니다.");
  }
  if (item.official && /^joint statement from .+ on\s/i.test(title) &&
      /(?:researchers?|research).{0,105}(?:found|identified|discover)|\breport (?:weaknesses|vulnerabilit)/i.test(summary) &&
      /weakness|vulnerabilit/i.test(summary)) {
    return decision("A", "joint_research_disclosure", "공동 공식 발표에 새로 확인한 연구 결과가 구체적으로 명시됐습니다.");
  }
  if (item.official && /\bexpand(?:s|ing|ed)?\b.{0,30}\baccess\b/i.test(title) &&
      /\b(?:eligible|qualifying)\b.{0,100}\b(?:can get|can access|are eligible for|now have access)\b/i.test(summary) &&
      /\b(?:no monthly (?:platform )?fee|\d+\s*% off usage|statewide agreement|available starting)\b/i.test(summary)) {
    return decision("B1", "official_access_terms", "공식 발표에 새로 이용할 수 있는 대상과 구체적인 적용 조건이 명시됐습니다.");
  }
  const planned = /출시\s*임박|예약.*(?:시작|일정)|출시\s*예정|정식\s*출시(?:에)?\s*앞서|\b(?:coming|next) (?:weeks?|months?)\b|\bwill roll out\b/i.test(text);
  const demo = /\b(?:demo|demonstration)\b|시연|출시에\s*앞서|소개\s*페이지|행사.{0,30}(?:선보|공개)|컨퍼런스.{0,60}(?:공개|첫선)|콘퍼런스.{0,60}첫선/i.test(title + " " + summary);
  const limited = /승인.{0,16}(?:일부|고객)|일부.{0,20}(?:우선|제공)|우선\s*제공|\b(?:preview|selected customers|approved customers)\b/i.test(text);
  const independentModel = /(?:새로운?|신규|세대).{0,22}(?:AI\s*)?모델.{0,30}(?:공개|출시)|모델의?\s*가중치.{0,30}공개|(?:베이스|base).{0,30}(?:모델|가중치).{0,30}공개|\b(?:launches|releases|released|introduces)\b.{0,60}\b(?:model|weights)\b/i.test(text);
  const firstPartyModelAnnouncement = item.official && /\ba new generation of\b/i.test(title) && /^\s*(?:a |our )?new\b.{0,35}\bmodel\b/i.test(summary);
  if ((independentModel || firstPartyModelAnnouncement) && !limited && !planned && !demo) {
    return decision("A", "independent_model_release", "새 독립 모델·가중치 공개가 구체적으로 제시된 중요 변화 후보입니다.");
  }
  if (/\b(?:publicly exposed|servers?.{0,65}exposed|exposed.{0,30}(?:web|internet))\b|서버.{0,30}공개\s*노출|대규모.{0,15}(?:침해|유출|해킹)/i.test(title)) {
    return decision("A", "concrete_security_exposure", "구체적인 공개 보안 노출·침해 사건이 제시됐으며 피해 확정과는 구분합니다.");
  }
  if (/\bcomplet(?:e|ed|es).{0,45}(?:acquisition|takeover)\b|인수\s*완료/i.test(text)
    && /\$\s*\d+(?:\.\d+)?\s*(?:B\b|billion)|\b\d+(?:\.\d+)? billion\b|\d+조.{0,10}인수/i.test(text)) {
    return decision("A", "completed_large_acquisition", "대형 규모와 인수 완료가 함께 명시된 산업 구조 변화 후보입니다.");
  }
  if (/\b(?:stop making|end production|cease production|discontinue|wind.{0,8}down.{0,15}production)\b|생산\s*(?:종료|중단)|단종\s*(?:결정|발표)/i.test(title)) {
    return decision("A", "product_retirement", "구체적인 생산 종료·제품 수명주기 변경 결정이 제시됐습니다.");
  }
  if (planned || demo) {
    return decision("B2", "planned_or_demonstrated", "예약·예정·시연·사전 소개이며 현재 제공되는 기능으로 확정하지 않았습니다.");
  }
  if (/\b(?:benchmark|partnering|partnership|funding|raises?|raised|acquisition|ipo|scouts|spending|loan|report)\b|벤치마크|투자\s*유치|조달|실적|영업익|대표|인수|위원회|정책|입법|규제|수주|지원|협력|생태계|고용|취업문/i.test(title)
    && !/기능\s*(?:강화|추가|확대)|\b(?:new feature|now available)\b/i.test(title)) {
    return decision("B2", "industry_policy_or_research", "인사·투자·정책·연구·사업 동향이며 직접적인 현재 기능·이용 조건 변화와 구분했습니다.");
  }
  const current = /기능을?\s*(?:추가|도입)|기능.{0,18}추가했다|(?:모델|API).{0,90}우선\s*제공|우선\s*제공된다|\bnow rolling out\b|\bthere are now\b.{0,60}\bapps\b|\bnew features and integrations\b|\b(?:users? can now|now available|now supports|now offers)\b|\b(?:added|introduced|launched)\b.{0,70}\b(?:feature|capability|support|workspace)/i.test(text)
    || (/출시했다|도입했다고|\b(?:introduces|launches|adds)\b/i.test(title + " " + summary) && /기능|작업\s*공간|앱\s*형태|\b(?:feature|collaborate|apps|agent)\b/i.test(text));
  const priceOrAccess = /(?:요금|가격|접근\s*권한|이용\s*조건).{0,30}(?:변경|인상|인하|적용)|\b(?:price cut|pricing change|now free|access expanded)\b/i.test(title + " " + summary);
  const explicitAccessInOfficialPost = item.officialAccount && /\byou can now\s+\w+|\bnow yours to connect\b.{0,100}\bavailable in\b/i.test(title);
  if (explicitAccessInOfficialPost || (summary.trim() && (current || priceOrAccess))) {
    return decision("B1", "reported_current_change", "자료에 구체적인 기능·이용 범위·조건과 현재 도입·추가·제공이 제시돼 있습니다.");
  }
  if (/우리.{0,35}(?:다면|까요)|무엇이.{0,25}(?:까요|까)/.test(summary) && !/출시|공개|도입|추가|발표/.test(title))return decision("C", "essay_format", "질문·서술형 에세이이며 구체적인 새 제공 변화가 제시되지 않았습니다.");
  if (/행사|개최|전략\s*공유|\b(?:parents want|companies are answering)\b/i.test(title)) {
    return decision("C", "context_or_event", "행사·시장 동향 소개이며 구체적인 신규 제공 변화가 명시되지 않았습니다.");
  }
  return decision("B2", "change_not_established", "제목·요약만으로 현재 기능 제공을 확정할 수 없어 잠정 동향으로 남겼습니다.");
}

/**
 * Beat fit for the personal account: an AI product, model or feature change a reader can see or try.
 * Wording classes only (no company or outlet names). Business, personnel, policy, bulletin and
 * general-tech items stay in the pool but rank after fitting topics; nothing is removed here.
 */
export type TopicFit = { status: "product" | "other"; rule: string; method: "metadata_rules_v1" };
const AI_TERMS = /\bA\.?I\b|인공지능|생성형|\bLLMs?\b|챗봇|\bchatbots?\b|에이전트|\bagents?\b|\bagentic\b|\bmodels?\b|모델|\bGPT|어시스턴트|\bassistants?\b|머신러닝|machine learning|딥러닝/i;
const PRODUCT_CHANGE = /출시|공개|선보(?:였|인|여|이)|도입|추가|개시|업데이트|업그레이드|기능|탑재|연동|베타|무료\s*(?:제공|공개|이용)|정식\s*(?:서비스|제공)|이용\s*가능|(?:쓸|사용할|이용할)\s*수\s*있|새\s*(?:모델|버전|앱)|\b(?:launch(?:es|ed|ing)?|releas(?:e|es|ed|ing)|introduc(?:e|es|ed|ing)|roll(?:s|ed|ing)? out|now (?:available|live|supports?|offers?)|available (?:now|today|to|in|for)|can now|lets? (?:you|users|people|anyone)|adds?|added|brings?|integrat(?:es|ed|ion|ions)|new\s+(?:[\w-]+\s+){0,3}(?:features?|models?|apps?|tools?|versions?|plans?|modes?)|beta|preview)\b/i;
const BULLETIN_FORMAT = /^\s*\[(?:게시판|포토|인사|부고|동정|단신|알림|화제)\]|단신$/;
/**
 * item.official: the item is the provider's own post, so its summary lead describes that post.
 * A news lead often names launches only as background, so a report's change wording is read from
 * its title (plus the B1/planned grades, which already weigh the summary). aiSource: an official
 * catalog source whose beat is AI or AI media; other items need an AI term in the title or lead.
 */
export function assessTopicFit(item: { title: string; summary?: string; official?: boolean }, value: TopicNewsValue, aiSource: boolean): TopicFit {
  const title = item.title.normalize("NFKC").replace(/<[^>]*>/g, " ");
  const lead = `${title} ${(item.summary ?? "").normalize("NFKC").replace(/<[^>]*>/g, " ").slice(0, 240)}`;
  const fit = (status: TopicFit["status"], rule: string): TopicFit => ({ status, rule, method: "metadata_rules_v1" });
  if (BULLETIN_FORMAT.test(title)) return fit("other", "bulletin_format");
  // Reuse the existing news-value classes: these are by definition not a current feature/terms change.
  if (value.rule === "personnel_or_allegation" || value.rule === "industry_policy_or_research") return fit("other", "business_or_policy");
  const product = value.grade === "A" && value.rule === "independent_model_release" || value.grade === "B1" || value.rule === "planned_or_demonstrated" || PRODUCT_CHANGE.test(item.official ? lead : title);
  const ai = aiSource || AI_TERMS.test(lead);
  if (product && ai) return fit("product", "ai_product_change");
  return fit("other", ai ? "ai_without_product_change" : "outside_ai_beat");
}

export type NewsRankEvidence = { newsValue: TopicNewsValue; coverage: { mediaCount: number; domestic: unknown[]; international: unknown[] }; publishedAt: string | null; topicFit?: TopicFit; officialUrls?: string[] };
/**
 * v6: beat fit → news value → collected official source → coverage → B1 → time.
 * An official source matters for rank because the chosen topic must pass the official-source gate
 * before production (products/instagram_threads/source/news_freshness.py); evidence without these
 * fields (older stored results) compares equal on them.
 */
export function compareTopicNewsEvidence(a: NewsRankEvidence, b: NewsRankEvidence): number {
  const fitLevel = (e: NewsRankEvidence) => e.topicFit?.status === "other" ? 0 : 1;
  const officialLevel = (e: NewsRankEvidence) => (e.officialUrls?.length ?? 0) > 0 ? 1 : 0;
  return fitLevel(b) - fitLevel(a)
    || newsValueLevel(b.newsValue) - newsValueLevel(a.newsValue)
    || officialLevel(b) - officialLevel(a)
    || newsCoverageBand(b.coverage.mediaCount) - newsCoverageBand(a.coverage.mediaCount)
    || Number(b.coverage.domestic.length > 0 && b.coverage.international.length > 0) - Number(a.coverage.domestic.length > 0 && a.coverage.international.length > 0)
    || Number(b.newsValue.grade === "B1") - Number(a.newsValue.grade === "B1")
    || (b.publishedAt ?? "").localeCompare(a.publishedAt ?? "");
}
