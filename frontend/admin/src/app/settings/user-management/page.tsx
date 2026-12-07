"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, type AdminRole, type AdminUser, type AdminUserPage } from "@/lib/api";
import { confirmAction } from "@/lib/confirmAction";
import { SkeletonListRow } from "@/components/skeletons/Skeleton";
import { PaginationBar } from "@/components/universities/PaginationBar";
import { ADMIN_PAGE_SIZE } from "@/lib/pagination";


const AV_PAIRS = [
  { bg: "bg-[#DDE5F4]", fg: "text-primary" },
  { bg: "bg-[#E4E0F7]", fg: "text-[#5B3FBF]" },
  { bg: "bg-[#DCEFE6]", fg: "text-status-green" },
  { bg: "bg-[#F6E4DC]", fg: "text-[#A2542C]" },
];
const BANNER_CLASSES = { success: "border-brand/30 bg-brand/10 text-brand-tint", error: "border-status-red/30 bg-status-red/10 text-status-red-tint" };
function genPassword(){const c="ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789";let o="";for(let i=0;i<14;i++)o+=c[Math.floor(Math.random()*c.length)];return o}

export default function SettingsUsersPage(){
  const[userPage,setUserPage]=useState<AdminUserPage|null>(null);const[page,setPage]=useState(1);const[debouncedSearch,setDebouncedSearch]=useState("");const[roles,setRoles]=useState<AdminRole[]|null>(null);
  const[banner,setBanner]=useState<{type:"success"|"error",message:string}|null>(null);
  const[tab,setTab]=useState("all");const[search,setSearch]=useState("");const[inviteOpen,setInviteOpen]=useState(false);
  const[email,setEmail]=useState("");const[password,setPassword]=useState("");const[newRoleId,setNewRoleId]=useState("admin");
  const[creating,setCreating]=useState(false);const[resettingUserId,setResettingUserId]=useState<string|null>(null);const[removingUserId,setRemovingUserId]=useState<string|null>(null);
  // One server-side page: the role tab, (debounced) search and page number are all applied by the backend.
  const queryRef=useRef({page,role:tab==="all"?undefined:tab,search:debouncedSearch});queryRef.current={page,role:tab==="all"?undefined:tab,search:debouncedSearch};
  const reqId=useRef(0);
  const loadUsers=useCallback(async()=>{const id=++reqId.current;try{const q=queryRef.current;const r=await api.listAdminUsersPage({page:q.page,pageSize:ADMIN_PAGE_SIZE,role:q.role,search:q.search});if(id===reqId.current)setUserPage(r)}catch{if(id===reqId.current)setBanner({type:"error",message:"We couldn't load users and roles. Please refresh."})}},[]);
  const refresh=useCallback(async()=>{try{setRoles(await api.listAdminRoles())}catch{setBanner({type:"error",message:"We couldn't load users and roles. Please refresh."})}await loadUsers()},[loadUsers]);
  useEffect(()=>{api.listAdminRoles().then(setRoles).catch(()=>setBanner({type:"error",message:"We couldn't load users and roles. Please refresh."}))},[]);
  useEffect(()=>{void loadUsers()},[loadUsers,page,tab,debouncedSearch]);
  useEffect(()=>{const t=setTimeout(()=>setDebouncedSearch(search),300);return()=>clearTimeout(t)},[search]);
  const roleOpts=useMemo(()=>roles??[],[roles]);
  async function createUser(){const em=(email||"").trim();if(!em||em.indexOf("@")<0){setBanner({type:"error",message:"Enter a valid email address."});return};setCreating(true);try{await api.createAdminUser(em,password,newRoleId);setEmail("");setPassword("");setBanner({type:"success",message:`${em} was added.`});setInviteOpen(false);await refresh()}catch(exc){setBanner({type:"error",message:exc instanceof Error?exc.message:"We couldn't create that account."})}finally{setCreating(false)}}
  async function toggleActive(user:AdminUser){try{await api.updateAdminUser(user.user_id,user.role_id,!user.is_active);await refresh()}catch(exc){setBanner({type:"error",message:exc instanceof Error?exc.message:"We couldn't update that account."})}}
  async function changeRole(user:AdminUser,rId:string){try{await api.updateAdminUser(user.user_id,rId,user.is_active);await refresh()}catch(exc){setBanner({type:"error",message:exc instanceof Error?exc.message:"We couldn't update that account."})}}
  function requestPasswordReset(user:AdminUser){confirmAction({title:"Send password reset?",description:`A real reset link will be emailed to ${user.email}. It expires in 30 minutes and can only be used once.`,confirmLabel:"Send reset email",destructive:false,onConfirm:()=>void performPasswordReset(user)})}
  async function performPasswordReset(user:AdminUser){setResettingUserId(user.user_id);try{await api.triggerPasswordReset(user.user_id);setBanner({type:"success",message:`Password reset email sent to ${user.email}.`})}catch(exc){setBanner({type:"error",message:exc instanceof Error?exc.message:"We couldn't send that reset email."})}finally{setResettingUserId(null)}}
  function requestRemoveUser(user:AdminUser){confirmAction({title:"Remove this account?",description:`${user.email} will permanently lose access. This can't be undone.`,confirmLabel:"Remove account",destructive:true,onConfirm:()=>void performRemoveUser(user)})}
  async function performRemoveUser(user:AdminUser){setRemovingUserId(user.user_id);try{await api.deleteAdminUser(user.user_id);setBanner({type:"success",message:`${user.email} was removed.`});await refresh()}catch(exc){setBanner({type:"error",message:exc instanceof Error?exc.message:"We couldn't remove that account."})}finally{setRemovingUserId(null)}}
  const tabs=useMemo(()=>[{id:"all",label:"All accounts"},...roleOpts.map(x=>({id:x.role_id,label:x.display_name}))],[roleOpts]);
  const tabCounts=useMemo(()=>{const by=userPage?.counts_by_role??{};const c:Record<string,number>={all:Object.values(by).reduce((a,b)=>a+b,0)};roleOpts.forEach(r=>{c[r.role_id]=by[r.role_id]??0});return c},[userPage,roleOpts]);
  const filtered=userPage?.items??[];
  const total=userPage?.total??0;const totalPages=Math.max(1,Math.ceil(total/ADMIN_PAGE_SIZE));
  // Removing the last account on the last page leaves us past the end.
  useEffect(()=>{if(userPage&&page>totalPages)setPage(totalPages)},[userPage,page,totalPages]);
  const pageFrom=total===0?0:(page-1)*ADMIN_PAGE_SIZE+1;const pageTo=Math.min(page*ADMIN_PAGE_SIZE,total);
  const pageNumbers=Array.from({length:totalPages},(_,k)=>k+1).filter(n=>n===1||n===totalPages||Math.abs(n-page)<=2);
  const activeCount=userPage?.active??0;const suspendedCount=userPage?.suspended??0;

  return (<>
  <div className="w-full max-w-[1180px] mx-auto pt-[clamp(22px,3vw,36px)] px-[clamp(16px,3vw,32px)] pb-24 flex flex-col gap-5.5">
    {/* Header */}
    <div className="flex flex-wrap items-start gap-4">
      <div className="flex-[1_1_340px] min-w-65">
        <h1 className="m-0 font-display text-[clamp(23px,3vw,28px)] font-bold tracking-[-0.035em] text-ink-strong leading-[1.15]">Staff accounts</h1>
        <p className="mt-1.5 text-[13.5px] text-ink-muted max-w-[62ch] text-pretty">Create accounts for your team and assign each one a role. To change what a role can do, edit it in Access control.</p>
      </div>
      <button type="button" onClick={()=>{setInviteOpen(!inviteOpen);if(!inviteOpen){setEmail("");setPassword(genPassword());setNewRoleId(roleOpts[0]?.role_id??"admin")}}}
        className="flex-none inline-flex items-center gap-2 h-9 px-3.5 rounded-[7px] border-0 bg-navy-deep text-white font-sans text-[12.5px] font-semibold whitespace-nowrap cursor-pointer hover:bg-primary">
        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"></path><circle cx="9" cy="7" r="4"></circle><path d="M19 8v6"></path><path d="M22 11h-6"></path></svg>Add account</button>
    </div>
    {banner&&(<div className={`flex items-start gap-2.5 rounded-xl border py-3.5 px-4 text-[13px] font-semibold ${BANNER_CLASSES[banner.type]}`}>{banner.message}</div>)}
    {inviteOpen&&(<div className="bg-surface border border-line rounded-xl py-4 px-4.5 flex flex-wrap items-end gap-3.5 animate-[fin_.16s_ease-out]">
      <label className="flex-[2_1_260px] min-w-50 flex flex-col gap-1.5"><span className="text-[10.5px] font-semibold tracking-[0.09em] uppercase text-ink-subtle">Email</span><input type="email" value={email} onChange={e=>setEmail(e.target.value)} placeholder="name@shabujglobal.com" className="h-9.5 border border-line rounded-md px-3 py-0 font-sans text-[13px] text-ink outline-none bg-surface-subtle focus:border-primary"/></label>
      <label className="flex-[1_1_200px] min-w-45 flex flex-col gap-1.5"><span className="text-[10.5px] font-semibold tracking-[0.09em] uppercase text-ink-subtle">Initial password</span><div className="flex gap-1.5"><input type="text" value={password} onChange={e=>setPassword(e.target.value)} className="flex-1 min-w-0 h-9.5 border border-line rounded-md px-3 py-0 font-mono text-[12px] text-ink bg-surface-subtle outline-none"/><button type="button" title="Generate" aria-label="Generate password" onClick={()=>setPassword(genPassword())} className="flex-none w-9.5 h-9.5 grid place-items-center border border-line rounded-md bg-surface text-ink-nav cursor-pointer hover:bg-hover-subtle"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M21 12a9 9 0 1 1-2.6-6.4"></path><path d="M21 3v6h-6"></path></svg></button></div></label>
      <label className="flex-[1_1_180px] min-w-40 flex flex-col gap-1.5"><span className="text-[10.5px] font-semibold tracking-[0.09em] uppercase text-ink-subtle">Role</span><select value={newRoleId} onChange={e=>setNewRoleId(e.target.value)} className="h-9.5 border border-line rounded-md px-2.5 py-0 font-sans text-[13px] text-ink bg-surface-subtle outline-none cursor-pointer">{roleOpts.map(r=>(<option key={r.role_id} value={r.role_id}>{r.display_name}</option>))}</select></label>
      <div className="flex gap-2 flex-none"><button type="button" onClick={createUser} disabled={creating} className={`h-9.5 px-4 py-0 rounded-[7px] border-0 bg-navy-deep text-white font-sans text-[12.5px] font-semibold whitespace-nowrap cursor-pointer hover:bg-primary ${creating?"opacity-50":"opacity-100"}`}>{creating?"Creating…":"Create account"}</button><button type="button" onClick={()=>setInviteOpen(false)} className="h-9.5 px-3.25 py-0 rounded-[7px] border border-line bg-surface font-sans text-[12.5px] font-semibold text-ink-nav cursor-pointer hover:bg-hover-subtle">Cancel</button></div></div>)}
    {/* Tabs */}
    <div className="flex flex-wrap items-center gap-4.5 border-b border-line">
      <div className="flex flex-wrap gap-4.5">{tabs.map(t=>(<button key={t.id} type="button" onClick={()=>{setTab(t.id);setPage(1)}} className={`border-0 bg-transparent pb-2.75 font-sans text-[13px] cursor-pointer hover:text-ink ${tab===t.id?"font-semibold text-ink-strong shadow-[inset_0_-2px_0_#17356E]":"font-medium text-ink-faint shadow-none"}`}>{t.label} <span className="text-[#A7AEBC] font-medium">{tabCounts[t.id]??0}</span></button>))}</div>
      <div className="ml-auto pb-1.75 relative min-w-50"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="#9AA3B2" strokeWidth="2" strokeLinecap="round" className="absolute left-0 top-2"><circle cx="11" cy="11" r="7"></circle><path d="m20 20-3.5-3.5"></path></svg><input value={search} onChange={e=>{setSearch(e.target.value);setPage(1)}} placeholder="Search email or user id" className="w-full h-6.5 border-0 bg-transparent pl-5.5 font-sans text-[13px] text-ink outline-none"/></div></div>
    {/* Table -- min-w-0 on the card + overflow-x-auto/min-w floor on the
        scroll region is this project's own established responsive-table
        pattern (see docs/alumni-ui.md's "Responsive table pattern"): a
        narrow viewport scrolls the table within its own card instead of
        squeezing every fixed-width column until they visually overlap. */}
    <div className="bg-surface border border-line rounded-xl min-w-0">
      <div className="overflow-x-auto">
      <div className="min-w-160 flex items-center gap-4 py-2.5 px-5 border-b border-[#EEF0F5] bg-surface-subtle rounded-t-xl">
        <span className="flex-[1_1_240px] min-w-45 text-[10.5px] font-semibold tracking-[0.09em] uppercase text-ink-subtle">Account</span>
        <span className="w-42 flex-none text-[10.5px] font-semibold tracking-[0.09em] uppercase text-ink-subtle">Role</span>
        <span className="w-26 flex-none text-[10.5px] font-semibold tracking-[0.09em] uppercase text-ink-subtle">Status</span>
        <span className="w-19 flex-none"/>
      </div>
      {!userPage?<ul className="min-w-160">{Array.from({length:6}).map((_,i)=>(<SkeletonListRow key={i} actionCount={2} />))}</ul>
      :filtered.length===0?<div className="min-w-160 py-12 px-5 text-center"><div className="font-display text-[15px] font-semibold text-ink-strong">No accounts match this filter</div><div className="mt-1.25 text-[12.5px] text-ink-faint">Try another role or clear the search.</div></div>
      :<ul className="min-w-160">{filtered.map((u,i)=>{const pair=AV_PAIRS[i%AV_PAIRS.length];return(<li key={u.user_id} className="flex items-center gap-4 py-3 px-5 border-b border-[#F2F4F8] hover:bg-surface-subtle">
        <div className="flex-[1_1_240px] min-w-45 flex items-center gap-2.75"><div className={`w-8 h-8 flex-none rounded-full grid place-items-center text-[11.5px] font-bold ${u.is_active?`${pair.bg} ${pair.fg}`:"bg-hover-subtle text-ink-subtle"}`}>{u.email.slice(0,2).toUpperCase()}</div><div className="min-w-0"><div className={`text-[13.5px] font-semibold whitespace-nowrap overflow-hidden text-ellipsis ${u.is_active?"text-ink-strong":"text-[#8A93A3]"}`}>{u.email}</div><div className="mt-0.5 font-mono text-[11px] text-ink-subtle whitespace-nowrap overflow-hidden text-ellipsis">{u.user_id}</div></div></div>
        <div className="w-42 flex-none"><select value={u.role_id} onChange={e=>changeRole(u,e.target.value)} className="w-full h-8 border border-line rounded-md px-2 py-0 font-sans text-[12.5px] text-ink bg-surface outline-none cursor-pointer">{roleOpts.map(r=>(<option key={r.role_id} value={r.role_id}>{r.display_name}</option>))}</select></div>
        <div className="w-26 flex-none"><button type="button" onClick={()=>toggleActive(u)} title={u.is_active?"Suspend":"Reactivate"} className={`inline-flex items-center gap-1.75 h-6.5 px-2.5 py-0 rounded-full font-sans text-[12px] font-semibold cursor-pointer hover:brightness-[.98] ${u.is_active?"border border-[#C9E9DC] bg-[#ECF8F3] text-status-green":"border border-line bg-paper text-[#8A93A3]"}`}><span className={`w-1.5 h-1.5 rounded-full flex-none ${u.is_active?"bg-status-green-dot":"bg-[#B9C2D2]"}`}/>{u.is_active?"Active":"Suspended"}</button></div>
        <div className="w-19 flex-none flex justify-end gap-1.5"><button type="button" title="Send password reset" aria-label="Send password reset" onClick={()=>requestPasswordReset(u)} disabled={resettingUserId===u.user_id} className={`grid place-items-center w-7.5 h-7.5 rounded-md border border-line bg-surface text-ink-nav hover:bg-hover-subtle ${resettingUserId===u.user_id?"cursor-not-allowed opacity-50":"cursor-pointer opacity-100"}`}><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round"><rect x="3" y="11" width="18" height="10" rx="2"></rect><path d="M7 11V7a5 5 0 0 1 10 0v4"></path></svg></button><button type="button" title="Remove account" aria-label="Remove account" onClick={()=>requestRemoveUser(u)} disabled={removingUserId===u.user_id} className={`grid place-items-center w-7.5 h-7.5 rounded-md border border-[#F5D3DA] bg-[#FEF3F5] text-[#D6224A] hover:bg-[#FBE3E8] ${removingUserId===u.user_id?"cursor-not-allowed opacity-50":"cursor-pointer opacity-100"}`}><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round"><path d="M3 6h18"></path><path d="M8 6V4h8v2"></path><path d="M6 6v14a2 2 0 0 0 2 2h8a2 2 0 0 0 2-2V6"></path></svg></button></div>
      </li>)})}</ul>}
      </div>
      <div className="py-3 px-5 text-[12.5px] text-ink-faint">{total} {total===1?"account":"accounts"} · {activeCount} active · {suspendedCount} suspended</div>
    </div>
  </div>
  {userPage!==null&&total>0&&(<PaginationBar pageFrom={pageFrom} pageTo={pageTo} total={total} page={page} totalPages={totalPages} pageNumbers={pageNumbers} onPageChange={setPage}/>)}
  </>)
}
