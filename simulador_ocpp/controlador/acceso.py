"""Comprueba si un usuario puede usar el conector solicitado."""


def motivo_denegacion(config, id_tag, ocupado=False):
    if ocupado:
        return 'ocupado_sin_cola'
    access = config.get('acceso')
    if access is None:
        return 'acceso_no_configurado'
    if access['tipo'] == 'privado':
        return None if id_tag == access['propietario'] else 'privado_otro_residente'
    if access['tipo'] == 'compartido':
        return None if id_tag in access['residentes'] else 'residente_no_autorizado'
    return 'tipo_acceso_invalido'
