/** Ce qui vaut pour toute l'organisation : ses préférences d'affichage et ses traductions. */
import type { FileLink } from './files'

/** Les préférences d'affichage de l'organisation (nom, logo, couleur, format de date), servies à tout utilisateur identifié. */
export interface OrgPreferences {
  organization_name?: string
  brand_color?: string
  date_format?: string
  /** La langue de l'organisation (`fr`, `en`) ; `my_language` : celle que l'utilisateur a choisie, qui passe avant. */
  language?: string
  my_language?: string
  logo?: FileLink
}

export interface TranslationCatalog {
  messages: Record<string, string>
  context: Record<string, string>
}

/** Ce que l'éditeur de traductions ouvre : le catalogue des plugins, la surcharge de l'organisation, et le résultat combiné. */
export interface TenantTranslations {
  language: string
  inherited: TranslationCatalog
  organization: TranslationCatalog
  catalog: TranslationCatalog
}
