let current=null;
let renderPoll=null;
let activeStage=null;
let stageVersions=[];
let workflowTemplates=[];
let designerStages=[];
let lastWorkflowDraft=null;
let sessionPrincipal=null;
const builtinWorkflows=new Set(["explainer","social_short","product_demo"]);
const $=id=>document.getElementById(id);
const esc=value=>String(value??"").replace(/[&<>"']/g,char=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[char]));

async function api(path,options={}){const token=localStorage.getItem("cvs_access_token");const headers={"Content-Type":"application/json",...(token?{Authorization:`Bearer ${token}`}:{}) ,...(options.headers||{})};const res=await fetch(path,{...options,headers});const data=res.status===204?null:await res.json();if(!res.ok)throw new Error(data?.detail||"请求失败");return data}
function toast(message){const el=$("toast");el.textContent=message;el.classList.add("show");setTimeout(()=>el.classList.remove("show"),2800)}

async function bootstrap(){
  try{
    const authStatus=await api("/api/auth/status");
    $("auth-access").hidden=!authStatus.authentication_required;
    $("access-token").value=localStorage.getItem("cvs_access_token")||"";
    if(authStatus.authentication_required&&!$("access-token").value){toast("请输入组织访问令牌后连接");return}
    sessionPrincipal=await api("/api/auth/session",{method:"POST"});
    $("admin-button").hidden=sessionPrincipal.role!=="owner";
    $("accept-invite").hidden=!sessionPrincipal.email;
    const [templates,model,queue,backends]=await Promise.all([api("/api/workflow-templates"),api("/api/model/status"),api("/api/render-queue"),api("/api/render-backends")]);
    setWorkflowTemplates(templates);
    const manimOption=$("render-backend").querySelector('option[value="manim"]');manimOption.disabled=!backends.manim.available;manimOption.textContent=backends.manim.available?"Manim · 高保真数学动画":"Manim · 当前环境不可用";
    $("model-status").textContent=model.enabled?`AI · ${model.model}`:"本地模式 · 未连接 AI";
    $("model-status").classList.toggle("model-online",model.enabled);
    $("worker-status").textContent=queue.online_worker_count?`Worker · ${queue.online_worker_count} 在线`:"Worker · 离线";
    $("worker-status").classList.toggle("model-online",queue.online_worker_count>0);
    await loadProjects();
  }catch(error){toast(error.message)}
}

async function openAdmin(){
  $("admin-modal").hidden=false;
  await loadIdentityAdmin();
}

async function loadIdentityAdmin(){
  try{
    const [members,invitations,tokens]=await Promise.all([api("/api/admin/members"),api("/api/admin/invitations"),api("/api/admin/service-tokens")]);
    $("member-list").innerHTML=`<h4>成员</h4>`+(members.length?members.map(item=>`<article><div><strong>${esc(item.email)}</strong><small>${esc(item.subject)}</small></div><span>${esc(item.role)} · ${esc(item.status)}</span></article>`).join(""):`<p>尚无通过邀请登记的成员。</p>`);
    $("invitation-list").innerHTML=`<h4>邀请记录</h4>`+(invitations.length?invitations.map(item=>{const state=item.revoked_at?"已撤销":item.accepted_at?"已接受":new Date(item.expires_at)<new Date()?"已过期":"待接受";return `<article><div><strong>${esc(item.email)}</strong><small>${esc(item.created_at)}</small></div><span>${esc(item.role)} · ${state}</span></article>`}).join(""):`<p>尚未创建邀请。</p>`);
    $("service-token-list").innerHTML=`<h4>令牌记录</h4>`+(tokens.length?tokens.map(item=>`<article><div><strong>${esc(item.name)}</strong><small>${item.last_used_at?`最近使用 ${esc(item.last_used_at)}`:"尚未使用"}</small></div><span>${esc(item.role)} · ${item.revoked_at?"已撤销":`有效至 ${esc(item.expires_at)}`}</span>${item.revoked_at?"":`<button data-revoke-token="${esc(item.id)}">撤销</button>`}</article>`).join(""):`<p>尚未创建服务令牌。</p>`);
    document.querySelectorAll("[data-revoke-token]").forEach(button=>button.onclick=async()=>{try{await api(`/api/admin/service-tokens/${button.dataset.revokeToken}`,{method:"DELETE"});$("token-secret").hidden=true;$("token-secret").textContent="";toast("服务令牌已撤销");await loadIdentityAdmin()}catch(error){toast(error.message)}});
  }catch(error){toast(error.message)}
}

function setWorkflowTemplates(templates,selectedKey){
  workflowTemplates=templates;
  $("workflow-template").innerHTML=templates.map(item=>`<option value="${esc(item.key)}" ${item.key===selectedKey?"selected":""}>${esc(item.name)} · v${item.version} — ${esc(item.stages.length)} 步</option>`).join("");
  $("workflow-source").innerHTML=templates.map(item=>`<option value="${esc(item.key)}" ${item.key===selectedKey?"selected":""}>${esc(item.name)} · v${item.version}</option>`).join("");
  if(!designerStages.length&&templates.length)loadDesignerSource(templates[0].key);
}

function loadDesignerSource(key){
  const template=workflowTemplates.find(item=>item.key===key);if(!template)return;
  designerStages=template.stages.map(item=>({...item,included:true}));
  $("workflow-title").value=builtinWorkflows.has(key)?`${template.name}（自定义）`:template.name;
  $("workflow-key").value=builtinWorkflows.has(key)?`${key}_custom`:key;
  $("workflow-description").value=template.description||"";
  lastWorkflowDraft=null;
  $("workflow-designer-status").textContent=builtinWorkflows.has(key)?"内置流程将另存为新的自定义流程。":`编辑后将创建 ${key} 的下一个版本。`;
  renderWorkflowDesigner();
}

function renderWorkflowDesigner(){
  $("workflow-stage-editor").innerHTML=designerStages.map((stage,index)=>{
    const required=["requirements","storyboard","animation_spec","final_review"].includes(stage.key);
    const immovable=stage.key==="requirements"||stage.key==="final_review";
    const canMoveUp=!immovable&&index>1;
    const canMoveDown=!immovable&&index<designerStages.length-2;
    return `<article class="workflow-stage-card ${stage.included?"included":"excluded"}" data-index="${index}">
      <div class="workflow-stage-order"><strong>${String(index+1).padStart(2,"0")}</strong><button type="button" data-move="-1" ${canMoveUp?"":"disabled"}>↑</button><button type="button" data-move="1" ${canMoveDown?"":"disabled"}>↓</button></div>
      <div class="workflow-stage-fields">
        <label class="stage-toggle"><input type="checkbox" data-field="included" ${stage.included?"checked":""} ${required?"disabled":""}> 启用 · ${esc(stage.key)}</label>
        <input data-field="title" value="${esc(stage.title)}" aria-label="阶段名称">
        <input data-field="description" value="${esc(stage.description)}" aria-label="阶段说明">
      </div>
      <label class="gate-toggle"><input type="checkbox" data-field="approval_gate" ${stage.approval_gate?"checked":""} ${stage.key==="final_review"?"disabled":""}> 审批门</label>
    </article>`;
  }).join("");
  document.querySelectorAll(".workflow-stage-card").forEach(card=>{
    const index=Number(card.dataset.index);
    card.querySelectorAll("[data-field]").forEach(input=>input.onchange=()=>{const field=input.dataset.field;designerStages[index][field]=input.type==="checkbox"?input.checked:input.value;renderWorkflowDesigner()});
    card.querySelectorAll("[data-move]").forEach(button=>button.onclick=()=>{const target=index+Number(button.dataset.move);[designerStages[index],designerStages[target]]=[designerStages[target],designerStages[index]];renderWorkflowDesigner()});
  });
}

async function saveWorkflow(publish){
  const stages=designerStages.filter(item=>item.included).map(({key,title,description,approval_gate})=>({key,title,description,approval_gate}));
  const body={key:$("workflow-key").value.trim(),name:$("workflow-title").value.trim(),description:$("workflow-description").value.trim(),stages};
  const status=$("workflow-designer-status");status.textContent="正在校验并保存…";
  try{
    const draft=await api("/api/workflow-templates/drafts",{method:"POST",body:JSON.stringify(body)});lastWorkflowDraft=draft;
    if(publish){
      const published=await api(`/api/workflow-templates/${encodeURIComponent(draft.key)}/versions/${draft.version}/publish`,{method:"POST"});
      const templates=await api("/api/workflow-templates");setWorkflowTemplates(templates,published.key);
      status.textContent=`${published.name} v${published.version} 已发布；新项目可立即使用。`;
      toast("自定义流程版本已发布");
    }else{
      status.textContent=`${draft.name} v${draft.version} 已保存为草稿，尚不可用于新项目。`;
      toast("流程草稿已保存");
    }
  }catch(error){status.textContent=error.message;toast(error.message)}
}

async function loadProjects(){
  const projects=await api("/api/projects");
  $("project-list").innerHTML=projects.map(project=>`<button class="project-item ${current?.project?.id===project.id?"active":""}" data-id="${esc(project.id)}"><strong>${esc(project.title)}</strong><small>${esc(project.status)} · ${esc(project.workflow_template||"explainer")}</small></button>`).join("")||"<small>还没有项目</small>";
  document.querySelectorAll(".project-item").forEach(button=>button.onclick=()=>openProject(button.dataset.id));
}

async function openProject(id){try{current=await api(`/api/projects/${id}`);renderProject();await loadProjects()}catch(error){toast(error.message)}}

function renderProject(){
  const {project,artifacts,workflow,model}=current;
  if(renderPoll){clearInterval(renderPoll);renderPoll=null}
  $("empty-state").hidden=true;$("project-view").hidden=false;
  $("project-title").textContent=project.title;$("project-status").textContent=project.status;
  $("workflow-name").textContent=`${workflow.name} · v${workflow.version} · ${workflow.stages.length} 个阶段`;
  $("project-model").textContent=`${model.enabled?`AI ${model.model}`:"确定性生成"} · ${project.render_backend==="manim"?"Manim":"Code Canvas"}`;
  $("project-model").classList.toggle("model-online",model.enabled);
  $("mode-actions").innerHTML=project.approval_mode==="auto_prep"?`<div class="auto-action"><span>自动完成可逆准备步骤，正式渲染仍需最终授权。</span><button id="prepare-all">自动准备</button></div>`:"";
  if($("prepare-all"))$("prepare-all").onclick=prepareAll;
  loadAssets();
  renderRenderPanel();
  $("stage-list").innerHTML=workflow.stages.map((stage,index)=>{
    const artifact=artifacts[stage.key];const available=current.next_stage===stage.key;
    const state=artifact
      ?artifact.stale
        ?`<span class="pill stale">上游已变更 · v${artifact.version}</span><button class="small generate" data-stage="${stage.key}" ${available?"":"disabled"}>重新生成</button><button class="small view" data-stage="${stage.key}">查看旧版</button>`
        :`<span class="pill ${artifact.approved||!stage.approval_gate?"approved":""}">${artifact.approved?"已批准":!stage.approval_gate?"自动通过":"待确认"} · v${artifact.version}</span><button class="small view" data-stage="${stage.key}">查看与修订</button>`
      :`<button class="small generate" data-stage="${stage.key}" ${available?"":"disabled"}>${available?"生成":"等待上一步"}</button>`;
    return `<div class="stage"><div class="stage-index">${String(index+1).padStart(2,"0")}</div><div><h3>${esc(stage.title)}</h3><p>${esc(stage.description)}</p></div><div class="stage-state">${state}</div></div>`;
  }).join("");
  document.querySelectorAll(".generate").forEach(button=>button.onclick=()=>generate(button.dataset.stage,button));
  document.querySelectorAll(".view").forEach(button=>button.onclick=()=>viewArtifact(button.dataset.stage));
}

async function loadAssets(){
  if(!current)return;
  try{
    const assets=await api(`/api/projects/${current.project.id}/assets`);
    $("asset-list").innerHTML=assets.length?assets.map(asset=>{const preview=asset.media_type.startsWith("image/")?`<img src="${esc(asset.url)}" alt="${esc(asset.filename)}">`:`<div class="asset-file-mark">${esc(asset.media_type.split("/")[0].toUpperCase())}</div>`;return `<article>${preview}<div><strong>${esc(asset.filename)}</strong><code>${esc(asset.id)}</code><small>${esc(asset.license_type)} · ${(asset.size_bytes/1024).toFixed(1)} KB</small>${asset.attribution?`<small>${esc(asset.attribution)}</small>`:""}</div></article>`}).join(""):`<p class="revision-empty">还没有项目素材。图片对象在动画 DSL 中使用 asset_id 引用这里的素材。</p>`;
  }catch(error){toast(error.message)}
}

async function generate(stage,button){
  const label=button?.textContent;if(button){button.disabled=true;button.textContent=current.model.enabled?"AI 生成中…":"生成中…"}
  try{await api(`/api/projects/${current.project.id}/stages/${stage}/generate`,{method:"POST"});toast("阶段产物已生成");await openProject(current.project.id);await viewArtifact(stage)}catch(error){toast(error.message);if(button){button.disabled=false;button.textContent=label}}
}

async function viewArtifact(stage){
  activeStage=stage;
  try{
    const [versions,messages]=await Promise.all([api(`/api/projects/${current.project.id}/stages/${stage}/versions`),api(`/api/projects/${current.project.id}/stages/${stage}/messages`)]);
    stageVersions=versions;const definition=current.workflow.stages.find(item=>item.key===stage);
    $("artifact-view").hidden=false;$("artifact-title").textContent=definition?.title||stage;
    $("artifact-version").innerHTML=versions.map(item=>`<option value="${item.version}">v${item.version}${item.approved?" · 已批准":""}</option>`).join("");
    $("artifact-version").onchange=()=>renderArtifactVersion(Number($("artifact-version").value));
    renderMessages(messages);$("revision-feedback").value="";$("revision-hint").textContent=current.model.message;$("revise-artifact").onclick=reviseArtifact;
    $("keyframe-previews").hidden=true;$("keyframe-previews").innerHTML="";
    renderArtifactVersion(versions[0].version);
  }catch(error){toast(error.message)}
}

function renderArtifactVersion(version){
  const artifact=stageVersions.find(item=>item.version===version);if(!artifact)return;
  $("artifact-content").textContent=JSON.stringify(artifact.content,null,2);
  $("artifact-provenance").textContent=`${artifact.generator}${artifact.model?` · ${artifact.model}`:""} · ${artifact.prompt_version}`;
  const latest=stageVersions[0];const definition=current.workflow.stages.find(item=>item.key===activeStage);let actions="";
  if(artifact.version===latest.version&&!artifact.approved&&!artifact.stale&&definition?.approval_gate!==false)actions+=`<button class="approve" id="approve-artifact">批准 v${artifact.version}</button>`;
  if(artifact.version===latest.version&&!artifact.stale&&definition?.approval_gate===false)actions+=`<span class="historical-note">此阶段未设置审批门，产物保存后已自动流转；仍可随时对话修订。</span>`;
  if(activeStage==="animation_spec"&&artifact.version===latest.version&&!artifact.stale)actions=`<button id="preview-artifact">生成关键帧预览</button>`+actions;
  if(artifact.stale)actions+=`<span class="historical-note">该版本受上游变更影响，已过期，必须重新生成后才能批准。</span>`;
  if(activeStage==="final_review"&&artifact.version===latest.version&&artifact.approved)actions+=`<button class="approve" id="authorize-render">授权正式渲染</button>`;
  if(artifact.version!==latest.version)actions+=`<span class="historical-note">历史版本仅供比较，修订始终基于最新版本。</span>`;
  $("artifact-actions").innerHTML=actions;
  if($("approve-artifact"))$("approve-artifact").onclick=()=>approve(activeStage,artifact);
  if($("preview-artifact"))$("preview-artifact").onclick=generatePreviews;
  if($("authorize-render"))$("authorize-render").onclick=()=>authorize(artifact);
}

async function generatePreviews(){
  const button=$("preview-artifact");button.disabled=true;button.textContent="编译预览中…";
  try{
    const result=await api(`/api/projects/${current.project.id}/preview`,{method:"POST"});
    const panel=$("keyframe-previews");panel.hidden=false;
    panel.innerHTML=`<p class="label">场景关键帧 · ${result.previews.length} 张</p><div>${result.previews.map(item=>`<figure><img src="${esc(item.url)}" alt="${esc(item.scene_id)}"><figcaption>${esc(item.scene_id)} · ${item.time_seconds}s</figcaption></figure>`).join("")}</div>`;
    toast("关键帧已由动画 DSL 编译生成");
  }catch(error){toast(error.message)}finally{button.disabled=false;button.textContent="生成关键帧预览"}
}

function renderMessages(messages){
  $("revision-messages").innerHTML=messages.length?messages.map(message=>`<div class="revision-message ${esc(message.role)}"><span>${message.role==="user"?"你":"系统"} · v${message.artifact_version||"-"}</span><p>${esc(message.content)}</p></div>`).join(""):`<div class="revision-empty">还没有修改记录。描述你不满意的地方，系统会生成新版本。</div>`;
  $("revision-messages").scrollTop=$("revision-messages").scrollHeight;
}

async function reviseArtifact(){
  const feedback=$("revision-feedback").value.trim();if(feedback.length<2){toast("请先写下具体修改意见");return}
  const button=$("revise-artifact");button.disabled=true;button.textContent=current.model.enabled?"AI 正在修订…":"正在记录修订…";
  try{const artifact=await api(`/api/projects/${current.project.id}/stages/${activeStage}/revise`,{method:"POST",body:JSON.stringify({feedback,actor:"user"})});toast(`已生成 v${artifact.version}，下游审批已按需失效`);await openProject(current.project.id);await viewArtifact(activeStage)}catch(error){toast(error.message)}finally{button.disabled=false;button.textContent="生成修订版本"}
}

async function approve(stage,artifact){try{await api(`/api/projects/${current.project.id}/stages/${stage}/approve`,{method:"POST",body:JSON.stringify({artifact_hash:artifact.content_hash,actor:"user",comment:"在 Web 工作台批准"})});$("artifact-view").hidden=true;toast("已批准并锁定当前版本");await openProject(current.project.id)}catch(error){toast(error.message)}}
async function prepareAll(){try{await api(`/api/projects/${current.project.id}/prepare-all`,{method:"POST"});toast("准备工作已完成，请检查最终清单");await openProject(current.project.id)}catch(error){toast(error.message)}}
async function authorize(checklist){const spec=current.artifacts.animation_spec;try{await api(`/api/projects/${current.project.id}/render/authorize`,{method:"POST",body:JSON.stringify({checklist_hash:checklist.content_hash,animation_spec_hash:spec.content_hash,actor:"user",acknowledge_warnings:true})});$("artifact-view").hidden=true;toast("正式渲染已授权，开始生成动画");await openProject(current.project.id);await startRender()}catch(error){toast(error.message)}}

function renderRenderPanel(){
  const panel=$("render-panel");const status=current.project.status;const visible=["render_authorized","rendering","delivery_ready"].includes(status);panel.hidden=!visible;if(!visible)return;
  if(status==="render_authorized"){panel.innerHTML=`<div class="render-panel-head"><div><h3>准备生成结果动画</h3><p>${current.project.render_backend==="manim"?"Manim 高保真渲染":"Code Canvas 确定性渲染"} · 1280×720 · H.264 MP4</p></div><button id="start-render">开始正式渲染</button></div>`;$("start-render").onclick=startRender;refreshRenderStatus();return}
  panel.innerHTML=`<div class="render-panel-head"><div><h3>正在生成动画</h3><p id="render-message">读取渲染任务…</p></div><button id="cancel-render">取消任务</button></div><div class="render-progress"><span id="render-progress-bar" style="width:0%"></span></div><div class="render-meta"><span id="render-percent">0%</span><span>QUEUE → DSL → FRAMES → MP4</span></div>`;$("cancel-render").onclick=cancelRender;refreshRenderStatus();renderPoll=setInterval(refreshRenderStatus,1000);
}

async function startRender(){try{const job=await api(`/api/projects/${current.project.id}/render/start`,{method:"POST"});current.project.status="rendering";$("project-status").textContent="rendering";showRenderJob(job);if(!renderPoll)renderPoll=setInterval(refreshRenderStatus,1000)}catch(error){toast(error.message)}}
async function cancelRender(){try{const job=await api(`/api/projects/${current.project.id}/render/cancel`,{method:"POST"});showRenderJob(job);toast(job.status==="canceled"?"任务已取消":"已请求安全取消") }catch(error){toast(error.message)}}
async function retryRender(){try{const job=await api(`/api/projects/${current.project.id}/render/retry`,{method:"POST"});current.project.status="rendering";$("project-status").textContent="rendering";showRenderJob(job);if(!renderPoll)renderPoll=setInterval(refreshRenderStatus,1000);toast("任务已重新进入队列")}catch(error){toast(error.message)}}
async function refreshRenderStatus(){try{const job=await api(`/api/projects/${current.project.id}/render`);if(job)showRenderJob(job)}catch(error){toast(error.message)}}
function showRenderJob(job){
  const panel=$("render-panel");panel.hidden=false;
  if(job.status==="completed"){if(renderPoll){clearInterval(renderPoll);renderPoll=null}current.project.status="delivery_ready";$("project-status").textContent="delivery_ready";const track=job.subtitle_url?`<track kind="subtitles" src="${esc(job.subtitle_url)}" srclang="zh" label="中文" default>`:"";const subtitleDownload=job.subtitle_url?`<a href="${esc(job.subtitle_url)}" download>下载字幕 VTT</a>`:"";panel.innerHTML=`<div class="render-panel-head"><div><h3>结果动画已生成</h3><p>${job.has_audio?"旁白、字幕和视频均已就绪。":"视频和字幕已就绪；当前未配置 TTS 旁白。"}</p></div><span class="pill approved">100%</span></div><div class="result-player"><video controls preload="metadata" src="${esc(job.output_url)}">${track}</video></div><div class="result-actions"><a href="${esc(job.output_url)}" download>下载 MP4</a>${subtitleDownload}<a href="${esc(job.output_url)}" target="_blank">单独打开视频</a></div>`;loadProjects();return}
  if(job.status==="failed"||job.status==="canceled"){if(renderPoll){clearInterval(renderPoll);renderPoll=null}const canceled=job.status==="canceled";panel.innerHTML=`<div class="render-panel-head"><div><h3>${canceled?"渲染已取消":"渲染失败"}</h3><p>${canceled?"可以随时重新加入持久化队列。":"自动重试已结束，可以人工重试。"}</p></div><button id="retry-render">重新入队</button></div>${job.error?`<p class="render-error">${esc(job.error)}</p>`:""}`;$("retry-render").onclick=retryRender;return}
  const waiting=job.status==="queued";const canceling=job.status==="cancel_requested";
  if(!$("render-progress-bar"))panel.innerHTML=`<div class="render-panel-head"><div><h3>${waiting?"等待渲染 Worker":"正在生成动画"}</h3><p id="render-message"></p></div><button id="cancel-render">${canceling?"正在取消":"取消任务"}</button></div><div class="render-progress"><span id="render-progress-bar"></span></div><div class="render-meta"><span id="render-percent"></span><span>QUEUE → DSL → FRAMES → MP4</span></div>`;
  if($("cancel-render")){ $("cancel-render").disabled=canceling; $("cancel-render").onclick=cancelRender; }
  const heading=panel.querySelector("h3");if(heading)heading.textContent=waiting?"等待渲染 Worker":canceling?"正在安全取消":"正在生成动画";
  $("render-message").textContent=job.message;$("render-progress-bar").style.width=`${job.progress}%`;$("render-percent").textContent=`${job.progress}%`;
}

$("close-artifact").onclick=()=>$("artifact-view").hidden=true;
$("admin-button").onclick=openAdmin;
$("accept-invite").onclick=async()=>{const token=window.prompt("粘贴管理员发给你的邀请令牌");if(!token)return;try{const member=await api("/api/invitations/accept",{method:"POST",body:JSON.stringify({token:token.trim()})});toast(`已加入组织 ${member.org_id}，角色 ${member.role}`)}catch(error){toast(error.message)}};
function closeAdmin(){for(const id of ["token-secret","invite-secret"]){$(id).hidden=true;$(id).textContent=""}$("admin-modal").hidden=true}
$("close-admin").onclick=closeAdmin;
$("admin-modal").onclick=event=>{if(event.target===$("admin-modal"))closeAdmin()};
$("save-access-token").onclick=()=>{localStorage.setItem("cvs_access_token",$("access-token").value.trim());bootstrap()};
$("workflow-source").onchange=event=>loadDesignerSource(event.target.value);
$("save-workflow-draft").onclick=()=>saveWorkflow(false);
$("workflow-designer-form").onsubmit=async event=>{event.preventDefault();const button=event.submitter;button.disabled=true;const label=button.textContent;button.textContent="发布中…";await saveWorkflow(true);button.disabled=false;button.textContent=label};
$("invite-form").onsubmit=async event=>{event.preventDefault();const button=event.submitter;button.disabled=true;try{const form=Object.fromEntries(new FormData(event.target));form.expires_hours=Number(form.expires_hours);const result=await api("/api/admin/invitations",{method:"POST",body:JSON.stringify(form)});const box=$("invite-secret");box.hidden=false;box.innerHTML=`<strong>邀请令牌仅显示这一次</strong><code>${esc(result.token)}</code><small>发送给 ${esc(result.email)}，对方登录后通过接受邀请接口提交。</small>`;toast("邀请已创建");await loadIdentityAdmin()}catch(error){toast(error.message)}finally{button.disabled=false}};
$("service-token-form").onsubmit=async event=>{event.preventDefault();const button=event.submitter;button.disabled=true;try{const form=Object.fromEntries(new FormData(event.target));form.expires_days=Number(form.expires_days);const result=await api("/api/admin/service-tokens",{method:"POST",body:JSON.stringify(form)});const box=$("token-secret");box.hidden=false;box.innerHTML=`<strong>服务令牌仅显示这一次</strong><code>${esc(result.token)}</code><small>请立即复制到密钥管理系统；数据库只保存 SHA-256 哈希。</small>`;event.target.reset();toast("服务令牌已创建");await loadIdentityAdmin()}catch(error){toast(error.message)}finally{button.disabled=false}};
$("asset-form").onsubmit=async event=>{event.preventDefault();if(!current){toast("请先选择项目");return}const button=event.submitter;button.disabled=true;button.textContent="上传校验中…";try{const token=localStorage.getItem("cvs_access_token");const response=await fetch(`/api/projects/${current.project.id}/assets`,{method:"POST",headers:token?{Authorization:`Bearer ${token}`}:{},body:new FormData(event.target)});const data=await response.json();if(!response.ok)throw new Error(data.detail||"上传失败");event.target.reset();toast(`素材已登记：${data.filename}`);await loadAssets()}catch(error){toast(error.message)}finally{button.disabled=false;button.textContent="上传并登记"}};
$("create-form").onsubmit=async event=>{event.preventDefault();const submit=event.submitter;const original=submit.innerHTML;submit.disabled=true;submit.innerHTML="正在建立…";const form=new FormData(event.target);const body=Object.fromEntries(form);body.duration_seconds=Number(body.duration_seconds);try{const project=await api("/api/projects",{method:"POST",body:JSON.stringify(body)});toast("项目已创建并选中");await openProject(project.id)}catch(error){toast(error.message)}finally{submit.disabled=false;submit.innerHTML=original}};
bootstrap();
