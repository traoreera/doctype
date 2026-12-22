/** Les champs d'un type de document : leur nature, leurs propriétés telles que `/meta` les sert, et ce qu'on peut leur filtrer. */
import type { ExprNode } from '../expr'

export type FieldType =
  | 'Text'
  | 'LongText'
  | 'Number'
  | 'Decimal'
  | 'Currency'
  | 'Rating'
  | 'Date'
  | 'Datetime'
  | 'Boolean'
  | 'Select'
  | 'Link'
  | 'Color'
  | 'Image'
  | 'Attach'
  | 'Table'
  | 'Int'
  | 'Percent'
  | 'Time'
  | 'Duration'
  | 'Code'
  | 'JSON'
  | 'TextEditor'
  | 'Password'
  | 'DynamicLink'

/** Deux types portent un nombre EXACT en chaîne canonique : tout ce qui vaut pour l'un vaut pour l'autre. */
export const isDecimalType = (t: FieldType): boolean => t === 'Decimal' || t === 'Currency'

/** L'état exigé de la cible d'un lien : un état, une liste d'états, ou `not_cancelled` (brouillon ou soumis). */
export type TargetStatus = 'draft' | 'submitted' | 'cancelled' | 'not_cancelled' | ('draft' | 'submitted' | 'cancelled')[]

/** Ce qu'une aide à la saisie fait choisir (`components/pickers/`). */
export type PickerKind = 'doctype' | 'field' | 'member' | 'condition' | 'template' | 'channel' | 'report'

export interface FieldMeta {
  fieldname: string
  label?: string
  fieldtype: FieldType
  required: boolean
  default?: unknown
  /** Decimal et Currency : le nombre de chiffres après la virgule (Decimal l'exige, Currency en a 2 par défaut). */
  decimals?: number
  /** Image, Attach : la taille maximale d'un fichier, en Mo. */
  max_mb?: number
  /** Rating : le nombre d'étoiles. */
  stars?: number
  /** Text : un format contrôlé à l'écriture ; `email`/`phone`/`url` sont rendus comme un lien, les codes-barres comme un texte (un lecteur tape puis valide). */
  format?: 'email' | 'phone' | 'url' | 'ean13' | 'upc' | 'code39' | 'code128'
  /** L'unité affichée à côté d'une quantité : `uom` (un champ du même document ou de la même ligne) ou `item.uom` (champ de la cible d'un Link). */
  unit_from?: string
  /** Select : le libellé de chaque valeur dans la langue de la page (`/meta`, translations.py). La VALEUR reste celle de `options`. */
  option_labels?: Record<string, string>
  /** Currency : la devise vient d'un champ (`currency`, `company.default_currency`, et dans une ligne `parent_currency`) : affichage seulement (M3). */
  currency_from?: string
  /** Link : les documents qu'on peut choisir (D29). Une valeur, ou `$champ` pour celle d'un autre champ du document (ou de la ligne). Le serveur l'exige aussi à l'écriture. */
  link_filters?: Record<string, unknown>
  /** Select : la liste des valeurs. Link : le nom du DocType cible. Table : le nom du DocType des lignes (voir `children`). Currency : le code ISO (EUR). */
  options?: string[] | string
  description?: string
  /** Text (et LongText pour `template`) : une aide à la saisie. La valeur gardée est la même qu'à la frappe, le serveur la juge pareil. */
  picker?: PickerKind
  /** `field`, `condition`, `template` : le champ voisin qui contient le nom du type de document. */
  picker_from?: string
  /** `field` : les seuls types de champ à proposer. */
  picker_types?: FieldType[]
  hidden: boolean
  in_list_view: boolean
  /** Montré mais jamais modifiable par l'utilisateur (le serveur refuse une mise à jour qui le change). */
  read_only?: boolean
  /**
   * Droits par champ (traoreera/doctype#74) : ce que CET utilisateur peut faire d'un champ RÉSERVÉ — `read` (le voir, pas le changer :
   * le serveur pose alors aussi `read_only`) ou `write`. Absent sur un champ ordinaire. Un champ qu'il ne peut pas lire n'est pas dans
   * `fields` du tout : le Desk n'a rien à masquer. Ce n'est qu'un affichage, le serveur rejuge chaque requête.
   */
  access?: 'read' | 'write'
  /** Table seulement : une sélection multiple (des étiquettes à saisir et à retirer) au lieu d'une grille. */
  multiselect?: boolean
  /** Une valeur ne se retrouve jamais sur deux documents (le serveur refuse le doublon). */
  unique?: boolean
  /** Libre tant qu'il est vide, figé dès qu'il a une valeur. */
  set_only_once?: boolean
  /** Jamais recopié par « Dupliquer » ni par un amendement. */
  no_copy?: boolean
  /** Reste modifiable quand le document est soumis. */
  allow_on_submit?: boolean
  /** `lien.champ` : la valeur est LUE du document que le Link désigne (jamais saisie). */
  fetch_from?: string
  /**
   * Calcul déclaratif écrit par le SERVEUR à chaque enregistrement (`a * b`, `a + b - c`, `sum(table.champ)`).
   * Le Desk ne calcule rien : il montre la valeur enregistrée et verrouille le champ. L'aperçu en direct, comme
   * pour `fetch_from`, reste à faire — en attendant, le total apparaît à l'enregistrement.
   */
  compute?: string
  /** Link, DynamicLink : l'état que doit avoir la cible (D23) ; le serveur refuse les autres (`link_status`). Voir `lib/docstatus.allowedDocstatus`. */
  target_status?: TargetStatus
  /** Arbres compilés par le serveur : le navigateur ne parse jamais de chaîne. */
  depends_on?: ExprNode
  mandatory_depends_on?: ExprNode
  read_only_depends_on?: ExprNode
}

/** Une valeur (égalité) ou `[opérateur, valeur]` : `!=`, `like`, `>`, `>=`, `<`, `<=`, `in`. */
export type FilterValue = unknown
export type Filters = Record<string, FilterValue>

/** Opérateurs permis par type de champ : miroir de `builder.FILTER_OPS` côté serveur. */
export const FILTER_OPS: Record<FieldType, readonly string[]> = {
  Text: ['=', '!=', 'like', 'in'],
  Select: ['=', '!=', 'in'],
  Link: ['=', '!=', 'like', 'in'],
  Number: ['=', '!=', '>', '>=', '<', '<=', 'between', 'in'],
  Decimal: ['=', '!=', '>', '>=', '<', '<=', 'between', 'in'],
  Currency: ['=', '!=', '>', '>=', '<', '<=', 'between', 'in'],
  Rating: ['=', '!=', '>', '>=', '<', '<=', 'between', 'in'],
  Datetime: ['=', '!=', '>', '>=', '<', '<=', 'between', 'in'],
  LongText: ['like'],
  Color: ['=', '!=', 'in'],
  Image: [], // un identifiant de fichier ne se filtre pas
  Attach: [],
  Date: ['=', '!=', '>', '>=', '<', '<=', 'between', 'in'],
  Boolean: ['=', '!='],
  Table: [], // un tableau de lignes ne se filtre ni ne se trie
  Int: ['=', '!=', '>', '>=', '<', '<=', 'between', 'in'],
  Percent: ['=', '!=', '>', '>=', '<', '<=', 'between', 'in'],
  Duration: ['=', '!=', '>', '>=', '<', '<=', 'between', 'in'],
  Time: ['=', '!=', '>', '>=', '<', '<=', 'between', 'in'],
  Code: ['like'],
  JSON: [],
  TextEditor: [], // du HTML ne se filtre pas
  Password: [], // un secret ne se compare jamais
  DynamicLink: ['=', '!=', 'like', 'in'],
}
