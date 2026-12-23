import test from 'node:test';import assert from 'node:assert/strict';
import {assessTopicNewsValue,assessTopicFit,compareTopicNewsEvidence} from './topic-news-value.ts';
const at='2026-11-08T00:00:00Z',item=(title,summary='',publishedAt=at)=>({title,summary,publishedAt});
const evidence=(grade,count,both=false)=>({newsValue:{grade},coverage:{mediaCount:count,domestic:both?[{}]:[],international:count?[{}]:[]},publishedAt:at});

test('current features, restricted provision, planned release and reference remain different',()=>{
 const cases=[
  [item('Acme releases a new AI model','Acme releases a new independent model for developers.'),'A'],
  [item('Acme adds shared workspaces','Users can now create shared workspaces in the existing app.'),'B1'],
  [item('Aster model preview','The API is now available to selected customers.'),'B1'],
  [item('Acme pricing change','New pricing change applies to existing subscriptions now.'),'B1'],
  [item('Acme introduces a shopping feature','The feature will roll out to users in coming weeks.'),'B2'],
  [item('Acme shows a speech model demo','A demonstration is available; no hosted access is provided.'),'B2'],
  [item('Acme appoints a new CEO','A new CEO joins the company.'),'B2'],
  [item('Aster funding news','Aster raised capital for its next product.'),'B2'],
  [item('Introducing New Feature'),'B2'],
  [item('How to use Acme workspaces','A tutorial for the existing feature.'),'C'],
 ];
 for(const [input,expected] of cases){const v=assessTopicNewsValue(input);assert.equal(v.grade,expected,JSON.stringify(input));assert.equal(v.provisional,true);assert.equal(v.method,'metadata_rules_v1');}
});
test('rank compares real coverage before B subtype, treats0/1 alike and ignores source labels',()=>{
 assert(compareTopicNewsEvidence(evidence('B2',4,true),evidence('B1',0))<0);
 assert(compareTopicNewsEvidence(evidence('B1',0),evidence('B2',1))<0);
 assert.equal(compareTopicNewsEvidence(evidence('B1',0),evidence('B1',1)),0);
 assert(compareTopicNewsEvidence(evidence('A',0),evidence('B1',5,true))<0);
 assert.equal(compareTopicNewsEvidence({...evidence('B1',0),official:true},{...evidence('B1',0),official:false}),0);
});
test('beat fit separates AI product changes from business, bulletin, general-tech and background mentions',()=>{
 const fit=(x,aiSource=false)=>assessTopicFit(x,assessTopicNewsValue(x),aiSource);
 const cases=[
  [{...item('Accurate transcription for real-world audio','Aster Transcribe 1 and Live 1 bring higher-accuracy streaming.'),official:true},true,'product'],
  [item('에이컴, 크롬 AI 비서에 스킬 자동 적용 기능 도입','에이컴이 AI 비서 기능을 넓혔다.'),false,'product'],
  [item('Aster in Docs can now apply saved AI skills'),false,'product'],
  [item('에이컴 14년차 엔지니어, AI 개발 속도에 항의하며 사임','그는 회사가 10일 공개한 모델과 출시 경쟁을 비판했다.'),false,'other'],
  [item('[게시판] 에이컴, AI 기술센터 개소 등 단신'),false,'other'],
  [item('에이컴, AI 플랫폼 투자 유치','에이컴이 AI 기능을 추가했다.'),false,'other'],
  [item('The next Orion game is a new shooter','A studio announced two new titles.'),false,'other'],
  [{...item('Partners launch next-generation network sites','Commercial sites now run on virtualized network software.'),official:true},false,'other'],
  [{...item('Investing in our home city','We are committing loans to a housing fund.'),official:true},true,'other'],
 ];
 for(const [input,aiSource,expected] of cases){const v=fit(input,aiSource);assert.equal(v.status,expected,input.title);assert.equal(v.method,'metadata_rules_v1');}
});
test('v6 order: beat fit, then value level, then a collected official source, then coverage; older evidence is unaffected',()=>{
 const fitted=(e,status,officialUrls=[])=>({...e,topicFit:{status,rule:'fixture',method:'metadata_rules_v1'},officialUrls});
 assert(compareTopicNewsEvidence(fitted(evidence('B2',0),'product'),fitted(evidence('A',5,true),'other'))<0);
 assert(compareTopicNewsEvidence(fitted(evidence('B2',0),'product',['https://openai.com/index/x']),fitted(evidence('B1',5,true),'product'))<0);
 assert(compareTopicNewsEvidence(fitted(evidence('A',0),'product'),fitted(evidence('B2',0),'product',['https://openai.com/index/x']))<0);
 // A self-declared flag is not a collected official URL.
 assert.equal(compareTopicNewsEvidence({...fitted(evidence('B1',0),'product'),official:true},fitted(evidence('B1',0),'product')),0);
});
