export type Name = { first: string; last: string }
  | string

export default function formatName(n: Name) {
  return typeof n === 'string' ? n : `${n.first} ${n.last}`
}
export { formatName }
