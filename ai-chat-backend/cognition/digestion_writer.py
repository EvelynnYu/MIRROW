"""Publish a locally checked, single-pass digestion with existing book transactions."""
from datetime import datetime
from . import books, maintenance as ledger, consolidation


def commit(plan, *, rid, source_date, source_ids):
    iid = ledger.digest({'digestion': rid, 'plan': plan})
    path = ledger.record_path(iid)
    if path.exists() and ledger.get(iid)['status'] == 'auto_applied':
        return iid
    domain, data, before = plan['domain'], plan['data'], plan['before']
    source_ids = plan.get('evidence_ids', source_ids)
    item = {'id': iid, 'status': 'applying', 'created_at': datetime.now().astimezone().isoformat(),
        'source_date': source_date, 'plan': {'domain': domain, 'name': data['name'], 'after': data['body'], **data},
        'proposal': {'domain': domain, 'name': data['name'], 'subject_id': data['subject_id'],
                     'knower_id': data['knower_id'], 'body': data['body'], 'evidence': []},
        'review': {}, 'reason': 'K 四书单次消化；已检查格式、目标与版本',
        'digestion_run_id': rid, 'validation': 'local_structure_and_targets', 'automatic': True}
    ledger.write(item)
    with books.LOCK:
        if domain == 'other' and not before:
            if any(e['subject_id'] == data['subject_id'] and e['name'] != data['name']
                   for e in books.catalog('other')):
                raise books.RevisionConflict('这位朋友已有书页，保留现有认识')
        if len(before) > 1:
            from .topics import carry_annotations
            transaction = consolidation.publish([{'target': before[0], 'sources': before, 'after': data['body'],
                'target_data': data, 'topics': (data['topics'] if 'topics' in data
                else carry_annotations(before[0].get('topics', []), before[0]['body'], data['body'])),
                'source_date': source_date, 'evidence_ids': source_ids, 'editor': 'K 四书消化归并'}], {0})
            item['consolidation_id'] = transaction['id']
            result = books._read(books.locate(domain, data['name']), domain)
        else:
            result = books.save(domain, before[0]['name'] if before else data['name'], data,
                receipt='maintenance:' + iid, editor='K 四书单次消化', provenance={
                    'maintenance_item_id': iid, 'digestion_run_id': rid, 'source_date': source_date,
                    'evidence_ids': source_ids, 'validation': 'local_structure_and_targets'})
    item.update(status='auto_applied', result_revision=result['revision'],
                completed_at=datetime.now().astimezone().isoformat())
    ledger.write(item)
    return iid
