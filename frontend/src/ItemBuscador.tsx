import { Autocomplete, TextField } from '@mui/material'
import type { SxProps, Theme } from '@mui/material'
import { api } from './api'
import { useEmpresa } from './Empresa'
import { useConsulta, useDebouncedValue } from './hooks'

type Sug = { id: string; descripcion: string }
const SUG0: Sug[] = []

/** Campo «Item (código o nombre)» con sugerencias: el texto sigue siendo el filtro (lo que escribas filtra), y la lista ayuda a completar el código.
 *  Elegir una sugerencia pone el código exacto en el campo. Las sugerencias respetan lo que el usuario puede ver en Control. */
export default function ItemBuscador({ valor, onChange, sx, label = 'Item (código o nombre)' }: { valor: string; onChange: (v: string) => void; sx?: SxProps<Theme>; label?: string }) {
  const { lista: empresa } = useEmpresa()
  const emp = empresa.join(',')
  const t = useDebouncedValue(valor.trim(), 250)
  const { datos } = useConsulta<Sug[]>(['control-items', t, emp], t.length >= 2 ? `/control/items?buscar=${encodeURIComponent(t)}${emp ? '&empresa=' + encodeURIComponent(emp) : ''}` : null)
  const sug = valor.trim().length >= 2 ? (datos ?? SUG0) : SUG0
  return (
    <Autocomplete freeSolo size="small" sx={sx} options={sug} value={null} inputValue={valor} filterOptions={x => x} blurOnSelect
      getOptionLabel={(o: string | Sug) => typeof o === 'string' ? o : o.id}
      isOptionEqualToValue={(a, b) => (typeof a === 'string' ? a : a.id) === (typeof b === 'string' ? b : b.id)}
      noOptionsText="Sin coincidencias"
      renderOption={(props, o) => { const { key, ...resto } = props as any; return <li key={key} {...resto}><b>{typeof o === 'string' ? o : o.id}</b>&nbsp;<span style={{ color: '#666', fontSize: 12 }}>{typeof o === 'string' ? '' : o.descripcion}</span></li> }}
      onInputChange={(_, v) => onChange(v)}
      renderInput={p => <TextField {...p} label={label} />} />)
}
