"""Fixed country list (spec 5.4 V5): ISO 3166 short names plus common English
and Spanish aliases. Code — never a model — decides whether an entity is a
country. Matching is case-folded and accent-insensitive."""
import unicodedata

_NAMES = """
Afghanistan|Albania|Algeria|Andorra|Angola|Antigua and Barbuda|Argentina|Armenia|Australia|
Austria|Azerbaijan|Bahamas|Bahrain|Bangladesh|Barbados|Belarus|Belgium|Belize|Benin|Bhutan|
Bolivia|Bosnia and Herzegovina|Botswana|Brazil|Brunei|Bulgaria|Burkina Faso|Burundi|Cabo Verde|
Cape Verde|Cambodia|Cameroon|Canada|Central African Republic|Chad|Chile|China|Colombia|Comoros|
Congo|Republic of the Congo|Democratic Republic of the Congo|DR Congo|DRC|Costa Rica|
Cote d'Ivoire|Ivory Coast|Croatia|Cuba|Cyprus|Czechia|Czech Republic|Denmark|Djibouti|Dominica|
Dominican Republic|Ecuador|Egypt|El Salvador|Equatorial Guinea|Eritrea|Estonia|Eswatini|
Swaziland|Ethiopia|Fiji|Finland|France|Gabon|Gambia|Georgia|Germany|Ghana|Greece|Grenada|
Guatemala|Guinea|Guinea-Bissau|Guyana|Haiti|Honduras|Hungary|Iceland|India|Indonesia|Iran|Iraq|
Ireland|Israel|Italy|Jamaica|Japan|Jordan|Kazakhstan|Kenya|Kiribati|North Korea|South Korea|
Korea|Kosovo|Kuwait|Kyrgyzstan|Laos|Latvia|Lebanon|Lesotho|Liberia|Libya|Liechtenstein|
Lithuania|Luxembourg|Madagascar|Malawi|Malaysia|Maldives|Mali|Malta|Marshall Islands|
Mauritania|Mauritius|Mexico|Micronesia|Moldova|Monaco|Mongolia|Montenegro|Morocco|Mozambique|
Myanmar|Burma|Namibia|Nauru|Nepal|Netherlands|Holland|New Zealand|Nicaragua|Niger|Nigeria|
North Macedonia|Macedonia|Norway|Oman|Pakistan|Palau|Palestine|State of Palestine|Panama|
Papua New Guinea|Paraguay|Peru|Philippines|Poland|Portugal|Qatar|Romania|Russia|
Russian Federation|Rwanda|Saint Kitts and Nevis|Saint Lucia|Saint Vincent and the Grenadines|
Samoa|San Marino|Sao Tome and Principe|Saudi Arabia|Senegal|Serbia|Seychelles|Sierra Leone|
Singapore|Slovakia|Slovenia|Solomon Islands|Somalia|South Africa|South Sudan|Spain|Sri Lanka|
Sudan|Suriname|Sweden|Switzerland|Syria|Taiwan|Tajikistan|Tanzania|Thailand|Timor-Leste|
East Timor|Togo|Tonga|Trinidad and Tobago|Tunisia|Turkey|Turkiye|Turkmenistan|Tuvalu|Uganda|
Ukraine|United Arab Emirates|UAE|United Kingdom|UK|Britain|Great Britain|England|Scotland|Wales|
Northern Ireland|United States|United States of America|USA|US|U.S.|America|Uruguay|
Uzbekistan|Vanuatu|Vatican City|Holy See|Venezuela|Vietnam|Viet Nam|Yemen|Zambia|Zimbabwe|
Greenland|Puerto Rico|Hong Kong|Macau|Western Sahara|
Afganistán|Albania|Argelia|Alemania|Arabia Saudita|Argentina|Australia|Austria|Bélgica|Belice|
Bolivia|Brasil|Bulgaria|Camboya|Camerún|Canadá|Chile|China|Colombia|Corea del Norte|
Corea del Sur|Costa Rica|Croacia|Cuba|Dinamarca|Ecuador|Egipto|El Salvador|
Emiratos Árabes Unidos|Escocia|Eslovaquia|Eslovenia|España|Estados Unidos|EE. UU.|EEUU|EE.UU.|
Estonia|Etiopía|Filipinas|Finlandia|Francia|Gales|Grecia|Guatemala|Haití|Honduras|Hungría|
India|Indonesia|Inglaterra|Irak|Irán|Irlanda|Islandia|Israel|Italia|Jamaica|Japón|Jordania|
Kenia|Líbano|Libia|Lituania|Marruecos|México|Nicaragua|Nigeria|Noruega|Nueva Zelanda|
Países Bajos|Pakistán|Panamá|Paraguay|Perú|Polonia|Portugal|Reino Unido|República Checa|
República Dominicana|Rumania|Rusia|Siria|Sudáfrica|Suecia|Suiza|Tailandia|Taiwán|Turquía|
Ucrania|Uruguay|Venezuela|Vietnam
"""


# Regions and blocs count like countries for grouping and recurrence: a story
# that shares only "Latin America" with another isn't the same story, and
# "Latin America: 10 items" is not a finding (24 Nov live brief).
_REGIONS = """Latin America|South America|Central America|North America|the Americas|Americas|Caribbean|
Europe|Western Europe|Eastern Europe|Asia|East Asia|South Asia|Southeast Asia|Central Asia|Asia-Pacific|
Middle East|Gulf|Persian Gulf|Africa|West Africa|East Africa|North Africa|Sub-Saharan Africa|Sahel|Balkans|
Scandinavia|Oceania|Arctic|Antarctica|Western Hemisphere|Global South|America Latina|Sudamérica|Europa|Asia"""


def _norm(s):
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode()
    return " ".join(s.lower().replace("the ", " ").split()).strip(" .")


COUNTRIES = {_norm(x) for x in (_NAMES + "|" + _REGIONS).replace("\n", "").split("|") if x.strip()}


def is_country(name):
    return _norm(name) in COUNTRIES
