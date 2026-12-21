"""Progreso FIFO por solicitud. Los medidores y las energías de transacción son independientes."""
import json, math, os
from pathlib import Path
from datos_control import epoch

MAX_PAUSA_S = 3600

def cierre_valido(row, tx):
    return (str(row['id']) == str(tx['transaction_pk'])
            and row['chargeBoxId'] == tx['charge_box_id']
            and int(row['connectorId']) == int(tx['evse_id'])
            and row.get('ocppIdTag', tx['id_tag']) == tx['id_tag']
            and row.get('stopEventActor') == 'station'
            and float(row['startValue']) == float(tx['start_value'])
            and math.isfinite(float(row['stopValue']))
            and float(row['stopValue']) >= float(tx['start_value']) >= 0
            and epoch(row['stopTimestamp']) >= epoch(tx['start_timestamp']))

class Progreso:
    def __init__(self, path, journal):
        self.path=Path(path)
        self.journal=journal
        self.state=json.loads(self.path.read_text(encoding='utf8')) if self.path.exists() else {}

    def write(self,box,item,event):
        self._commit({**self.state,box:item})
        self.journal(dict(event=event,box=box,**item))

    def _commit(self,updated):
        tmp=self.path.with_suffix('.tmp')
        with tmp.open('w',encoding='utf8') as out:
            json.dump(updated,out,allow_nan=False)
            out.flush()
            os.fsync(out.fileno())
        tmp.replace(self.path)
        self.state=updated

    def learning(self,box,tx,tag):
        item=self.state.get(box)
        if item and 'stop' not in item and item['tx']==str(tx) and tag and item['tag']==tag:
            return item.get('learning')

    def checkpoint_learning(self,changes):
        # Una escritura atomica por ciclo para todos los conectores.
        updated={}
        for box,(tx,tag,saved) in changes.items():
            item=self.state.get(box)
            if not item or 'stop' in item or item['tx']!=str(tx) or not tag or item['tag']!=tag:
                raise ValueError('Aprendizaje sin identidad activa')
            if item.get('learning')!=saved:
                updated[box]=dict(item,learning=saved)
        if updated:self._commit({**self.state,**updated})

    def close(self,box,tx,end):
        if not cierre_valido(end,tx):
            raise ValueError('Cierre no verificable')
        prev=self.state.get(box)
        if not prev or prev['tx'] != str(tx['transaction_pk']) or 'stop' in prev:
            return
        wh=float(end['stopValue'])-float(tx['start_value'])
        self.write(box,dict(prev,reason=end.get('stopReason'),stop=end['stopTimestamp'],
            meter_stop=float(end['stopValue']),transaction_wh=wh,
            cumulative_wh=prev['carry_wh']+wh),'cierre_solicitud')

    def open(self,box,tx,adapter):
        prev=self.state.get(box)
        n=str(tx['transaction_pk'])
        if prev and prev['tx']==n:
            if 'stop' in prev or prev['tag']!=tx['id_tag']:
                raise ValueError('Identidad de transaccion inconsistente')
            return prev['carry_wh']
        if prev and 'stop' not in prev:
            end=adapter.transaction_details(prev['tx'])['transaction']
            self.close(box,prev['identity'],end)
            prev=self.state[box]
        carry=0
        gap=None
        linked=False
        if prev and prev.get('reason')=='PowerLoss':
            gap=epoch(tx['start_timestamp'])-epoch(prev['stop'])
            linked=(prev['tag']==tx['id_tag'] and 0<=gap<=MAX_PAUSA_S
                    and prev['identity']['charge_box_id']==tx['charge_box_id']
                    and int(prev['identity']['evse_id'])==int(tx['evse_id']))
            if linked:
                if float(tx['start_value'])!=prev['meter_stop']:
                    raise ValueError('Contador discontinuo tras PowerLoss')
                carry=prev['cumulative_wh']
        identity={k:tx[k] for k in ('transaction_pk','charge_box_id','evse_id','id_tag','start_timestamp','start_value')}
        # La identidad OCPP cambia. El turno pertenece a la solicitud de energia.
        fifo_start = (prev.get('fifo_start', prev['identity']['start_timestamp'])
                      if linked else tx['start_timestamp'])
        self.write(box,dict(tx=n,fifo_start=fifo_start,tag=tx['id_tag'],identity=identity,carry_wh=carry,
            learning=prev.get('learning') if linked and gap<MAX_PAUSA_S else None,
            linked_tx=prev['tx'] if linked else None,gap_to_restart_s=gap),'inicio_solicitud')
        return carry
