"""Figura exportable del barrido terminado; requiere matplotlib."""
import json,sys
from pathlib import Path
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np

def main():
    folder=Path(sys.argv[1]);a=json.loads((folder/'analisis.json').read_text(encoding='utf-8'))
    methods=['completa','fija_6','fija_max_historico'];names=['Dinámica actual','Fija 6 kW','Fija histórica (7,946 kW)'];colors=['#138e8a','#d59021','#7462ba'];caps=[20,30,40]
    fig,axes=plt.subplots(1,2,figsize=(13,5.8),gridspec_kw={'width_ratios':[1.4,1]})
    x=np.arange(3)
    for j,m in enumerate(methods):
        values=[next(r['eligible_delivered_kwh'] for r in a['aggregated'] if r['capacity_kw']==c and r['method']==m) for c in caps]
        bars=axes[0].bar(x+(j-1)*.25,values,width=.24,label=names[j],color=colors[j])
        axes[0].bar_label(bars,fmt='%.0f',fontsize=9,padding=3)
    axes[0].set_xticks(x,[f'{c} kW' for c in caps]);axes[0].set_ylim(0,2200)
    axes[0].set_ylabel('Energía entregada, suma de 9 casos (kWh)')
    axes[0].set_title('Servicio a sesiones completamente evaluables')
    axes[0].legend(loc='lower right',fontsize=9)
    missed=[sum(r['uncovered'] for r in a['coverage_scored_period_only'] if r['method']==m) for m in methods]
    bars=axes[1].bar(x,missed,color=colors);axes[1].bar_label(bars,padding=3)
    axes[1].set_xticks(x,['Dinámica','Fija 6','Fija histórica']);axes[1].set_ylim(0,max(missed)*1.3)
    axes[1].set_ylabel('Ventanas de 40 s no cubiertas');axes[1].set_title('Reserva frente a subidas posteriores')
    for ax in axes:ax.spines[['top','right']].set_visible(False);ax.grid(axis='y',alpha=.18);ax.set_axisbelow(True)
    fig.suptitle('81 casos virtuales · tres capacidades, semillas y semanas',fontsize=15)
    fig.text(.05,.035,'Mismas sesiones por comparación; semillas cambian la base sintética. Sin OCPP ni latencia física.\nCobertura: 542.511 ventanas válidas por método, solapadas; no son cortes independientes ni garantía de seguridad.',fontsize=9)
    fig.tight_layout(rect=[0,.12,1,.93]);fig.savefig(folder/'comparacion.png',dpi=160);plt.close(fig)

if __name__=='__main__':main()
