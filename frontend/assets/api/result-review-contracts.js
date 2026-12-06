// Saved-result projection and comment operations. Nothing here reads a live file
// or infers trusted coordinates from raw patch text.
const object = value => value !== null && typeof value === 'object' && !Array.isArray(value);
const exact = (value, fields) => object(value) && Object.keys(value).length === fields.length && Object.keys(value).every(key => fields.includes(key));
const hex = value => typeof value === 'string' && /^[a-f0-9]{64}$/.test(value);
const identifier = value => typeof value === 'string' && /^[A-Za-z0-9][A-Za-z0-9._:-]{0,255}$/.test(value);
const fileId = value => typeof value === 'string' && /^rf_[a-f0-9]{32}$/.test(value);
const commentId = value => typeof value === 'string' && /^rc_[a-f0-9]{32}$/.test(value);
const deliveryId = value => typeof value === 'string' && /^rcd_[a-f0-9]{32}$/.test(value);
const revision = value => typeof value === 'string' && /^[1-9]\d{0,15}$/.test(value) && BigInt(value) < 2n ** 53n;
const queueRevision = value => typeof value === 'string' && /^[1-9]\d{0,18}$/.test(value) && BigInt(value) <= 9223372036854775807n;
const side = value => value === 'old' || value === 'new';
const coordinate = value => Number.isInteger(value) && value >= 0 && value < 2 ** 31;
const timestamp = value => typeof value === 'number' && Number.isFinite(value) && value >= 0;
const bytes = value => new TextEncoder().encode(value).length;
const unicode = value => typeof value === 'string' && !/[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/u.test(value);
const text = (value, max = 256) => unicode(value) && value.length > 0 && [...value].length <= max && value.trim() === value && !/[\x00-\x1f\x7f-\x9f]/.test(value);
const reason = value => value === null || value === '' || text(value, 128);
const patchText = value => unicode(value) && !value.includes('\0') && bytes(value) <= 102400;
const bodyText = value => unicode(value) && value.trim().length > 0 && [...value].length <= 2000 && bytes(value) <= 8000 && !/[\x00-\x08\x0b-\x1f\x7f-\x9f]/.test(value);
const queueStates = ['pending','paused','blocked','committed','received','running','unknown','succeeded','failed','cancelled','expired','rejected'];
function invalid(code = 'invalid_result_review') {const error = new Error(code); error.kind = 'contract'; error.code = code; throw error;}
export function freezeReview(value) {if (value && typeof value === 'object') {Object.values(value).forEach(freezeReview); Object.freeze(value);} return value;}
function selection(value) {
  if (!hex(value.result_digest) || !fileId(value.file_key) || !hex(value.hunk_digest) || !side(value.side) ||
      !coordinate(value.start_line) || value.start_line < 1 || !coordinate(value.end_line) ||
      value.end_line < value.start_line || value.end_line - value.start_line >= 50) invalid('invalid_review_selection');
}
function bound(value, expected, fields) {for (const key of fields) if (expected[key] !== undefined && value[key] !== expected[key]) invalid('review_scope_conflict');}
export function createReviewCommentBody(value) {
  if (!exact(value, ['client_token','result_digest','file_key','hunk_digest','side','start_line','end_line','body']) || !text(value.client_token,128) || !bodyText(value.body)) invalid('invalid_review_body');
  selection(value); return freezeReview({...value});
}
export function editReviewCommentBody(value) {
  if (!exact(value,['client_token','expected_revision','body']) || !text(value.client_token,128) || !revision(value.expected_revision) || !bodyText(value.body)) invalid('invalid_review_body');
  return freezeReview({...value});
}
function members(values) {
  if (!Array.isArray(values) || values.length < 1 || values.length > 50 || new Set(values.map(item=>item?.comment_id)).size !== values.length) invalid('invalid_review_delivery');
  return values.map(value=>{if (!exact(value,['comment_id','revision']) || !commentId(value.comment_id) || !revision(value.revision)) invalid('invalid_review_delivery'); return {...value};});
}
export function deliverReviewCommentsBody(value) {
  if (!exact(value,['client_token','comments']) || !text(value.client_token,128)) invalid('invalid_review_delivery');
  return freezeReview({client_token:value.client_token, comments:members(value.comments)});
}
export function lookupReviewCommentBody(value) {
  if (!exact(value,['client_token']) || !text(value.client_token,128)) invalid('invalid_review_token');
  return freezeReview({...value});
}
export function reviewCommentPathId(value) {if (!commentId(value)) invalid('invalid_review_comment_id');return value;}
export function reviewSourcePathId(value) {if (!identifier(value)) invalid('invalid_review_scope');return value;}
export function parseResultReviewFiles(value) {
  if (!exact(value,['result_digest','files','read_only_reason','request_id']) || !hex(value.result_digest) || !reason(value.read_only_reason) || !text(value.request_id) || !Array.isArray(value.files) || value.files.length > 128) invalid();
  let totalHunks = 0, totalLines = 0, totalBytes = 0;
  const fileKeys = new Set();
  const files = value.files.map(file=>{
    if (!exact(file,['file_key','path','old_path','status','hunks','commentable','reason_code']) || !fileId(file.file_key) || fileKeys.has(file.file_key) ||
        !unicode(file.path) || bytes(file.path) > 1024 || file.old_path !== null && (!unicode(file.old_path) || bytes(file.old_path) > 1024) ||
        !['added','modified','deleted','renamed','unknown'].includes(file.status) || !Array.isArray(file.hunks) || typeof file.commentable !== 'boolean' || !reason(file.reason_code)) invalid();
    fileKeys.add(file.file_key); const hunkKeys = new Set();let previous;
    const hunks = file.hunks.map(hunk=>{
      if (++totalHunks > 512 || !exact(hunk,['hunk_digest','old_start','old_count','new_start','new_count','lines','commentable','reason_code']) || !hex(hunk.hunk_digest) || hunkKeys.has(hunk.hunk_digest) ||
          !['old_start','old_count','new_start','new_count'].every(key=>coordinate(hunk[key])) || !hunk.old_count && !hunk.new_count ||
          hunk.old_count && !hunk.old_start || hunk.new_count && !hunk.new_start ||
          hunk.old_start + hunk.old_count >= 2 ** 31 || hunk.new_start + hunk.new_count >= 2 ** 31 ||
          !Array.isArray(hunk.lines) || typeof hunk.commentable !== 'boolean' || !reason(hunk.reason_code)) invalid();
      hunkKeys.add(hunk.hunk_digest);
      if (previous) for (const name of ['old','new']) {
        const start=hunk[name+'_start'],count=hunk[name+'_count'],last=previous[name+'_start'],size=previous[name+'_count'];
        if (start < last+size || start===last && (!count || !size)) invalid();
      }
      const next = {old:hunk.old_start,new:hunk.new_start}, ended = new Set();
      const lines = hunk.lines.map(line=>{
        if (++totalLines > 10000 || !exact(line,['side','number','text','no_newline']) || !side(line.side) || !coordinate(line.number) || line.number < 1 || !patchText(line.text) || typeof line.no_newline !== 'boolean' || ended.has(line.side) ||
            line.number !== next[line.side] || line.number >= hunk[line.side+'_start'] + hunk[line.side+'_count']) invalid();
        next[line.side]++; totalBytes += bytes(line.text); if (totalBytes > 204800) invalid();
        if (line.no_newline) ended.add(line.side); return {...line};
      });
      if (next.old !== hunk.old_start+hunk.old_count || next.new !== hunk.new_start+hunk.new_count) invalid();
      previous=hunk;return {...hunk,lines};
    });
    return {...file,hunks};
  });
  return freezeReview({...value,files});
}
export function selectReviewLines(review, value) {
  if (!exact(value,['file_key','hunk_digest','side','start_line','end_line']) || review.read_only_reason) invalid('invalid_review_selection');
  selection({...value,result_digest:review.result_digest});
  const file=review.files.find(row=>row.file_key===value.file_key),hunk=file?.hunks.find(row=>row.hunk_digest===value.hunk_digest);
  if (!file?.commentable || !hunk?.commentable) invalid('invalid_review_selection');
  const selected=hunk.lines.filter(line=>line.side===value.side && line.number>=value.start_line && line.number<=value.end_line);
  if (selected.length !== value.end_line-value.start_line+1 || selected.some((row,index)=>row.number!==value.start_line+index)) invalid('invalid_review_selection');
  return freezeReview({result_digest:review.result_digest,...value,quote:selected.map(line=>line.text).join('\n')});
}
export function parseReviewComment(value, expected = {}) {
  const fields=['comment_id','owner_id','session_id','command_id','result_digest','file_key','hunk_digest','side','start_line','end_line','quoted_text_digest','quoted_text','body','revision','state','delivery_item_id','created_s','updated_s','reason_code'];
  if (!exact(value,fields) || !commentId(value.comment_id) || !text(value.owner_id) || !identifier(value.session_id) || !identifier(value.command_id) || !hex(value.quoted_text_digest) || !revision(value.revision) || !['draft','delivered','body_unavailable'].includes(value.state) ||
      value.delivery_item_id !== null && !identifier(value.delivery_item_id) || value.state==='delivered' && value.delivery_item_id===null || value.state==='draft' && value.delivery_item_id!==null ||
      !timestamp(value.created_s) || !timestamp(value.updated_s) || value.updated_s<value.created_s || !reason(value.reason_code) ||
      (value.state==='body_unavailable' ? value.body!==null || value.quoted_text!==null : !bodyText(value.body) || !patchText(value.quoted_text))) invalid();
  selection(value);bound(value,expected,['comment_id','owner_id','session_id','command_id','result_digest','file_key','hunk_digest','side','start_line','end_line','revision','quoted_text_digest','quoted_text']);
  return freezeReview({...value});
}
export function parseReviewCommentList(value, expected = {}) {
  if (!exact(value,['comments','has_more','request_id']) || !Array.isArray(value.comments) || value.comments.length>50 || typeof value.has_more!=='boolean' || !text(value.request_id) || new Set(value.comments.map(row=>row?.comment_id)).size!==value.comments.length) invalid();
  return freezeReview({...value,comments:value.comments.map(row=>parseReviewComment(row,expected))});
}
export function parseReviewCommentMutation(value, expected = {}) {
  if (!exact(value,['comment','replayed','request_id']) || typeof value.replayed!=='boolean' || !text(value.request_id)) invalid();
  const comment=parseReviewComment(value.comment,expected);
  if (expected.minimum_revision && BigInt(comment.revision)<BigInt(expected.minimum_revision) || expected.body!==undefined && comment.body!==expected.body) invalid('review_operation_conflict');
  return freezeReview({...value,comment});
}
function sameMembers(actual, expected) {return JSON.stringify(actual)===JSON.stringify(expected);}
function queueMetadata(value, expected) {
  if (!exact(value,['item_id','state','command_id','revision']) || !identifier(value.item_id) || !queueStates.includes(value.state) || value.command_id!==null && !identifier(value.command_id) || !queueRevision(value.revision)) invalid();
  if (expected && (value.item_id!==expected.item_id || BigInt(value.revision)<BigInt(expected.revision) || expected.command_id!==null && value.command_id!==expected.command_id || value.revision===expected.revision && (value.state!==expected.state || value.command_id!==expected.command_id))) invalid('review_operation_conflict');
  return {...value};
}
function delivery(value, expected = {}) {
  if (!exact(value,['delivery_id','item_id','comments','created_s']) || !deliveryId(value.delivery_id) || !identifier(value.item_id) || !timestamp(value.created_s)) invalid();
  const comments=members(value.comments);if (expected.comments && !sameMembers(comments,expected.comments) || expected.delivery_id && value.delivery_id!==expected.delivery_id || expected.item_id && value.item_id!==expected.item_id) invalid('review_operation_conflict');
  return {...value,comments};
}
export function parseReviewCommentDelivery(value, expected = {}) {
  if (!exact(value,['delivery','queue','replayed','request_id']) || typeof value.replayed!=='boolean' || !text(value.request_id)) invalid();
  const saved=delivery(value.delivery,expected),queue=queueMetadata(value.queue,expected.queue);if (saved.item_id!==queue.item_id) invalid();
  return freezeReview({...value,delivery:saved,queue});
}
export function parseReviewCommentLookup(value, expected = {}) {
  if ((!exact(value,['operation','replayed','request_id']) && !exact(value,['operation','queue','replayed','request_id'])) || value.replayed!==true || !text(value.request_id) || !object(value.operation)) invalid();
  const op=value.operation;if (expected.kind && expected.kind!==op.kind) invalid('review_operation_conflict');
  if (op.kind==='deliver') {
    const {kind,...payload}=op,saved=delivery(payload,expected),queue=queueMetadata(value.queue,expected.queue);if (queue.item_id!==saved.item_id) invalid();
    return freezeReview({...value,operation:{kind,...saved},queue});
  }
  if (!['create','edit'].includes(op.kind) || !exact(op,['kind','comment_id','revision','created_s']) || !commentId(op.comment_id) || !revision(op.revision) || !timestamp(op.created_s) || value.queue!==undefined || expected.comment_id && op.comment_id!==expected.comment_id || expected.revision && op.revision!==expected.revision || expected.minimum_revision && BigInt(op.revision)<BigInt(expected.minimum_revision)) invalid('review_operation_conflict');
  return freezeReview({...value,operation:{...op}});
}
