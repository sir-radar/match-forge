-- matchforge-release: {"effect": "DATA_MUTATION", "previous_build_compatible": true, "reason": "Corrects the displayed country of 379 product teams from the placeholder World. Their IDs were derived from name and World (openfootball, football_data_uk); product_teams.origin_country (20261214124406) keeps World, so identity admission and native continuity derive the same IDs. Only rows whose country and origin_country are still World change. No team ID, alias, mapping, admission, fixture, merge, prediction or settlement row changes."}
-- +goose Up

-- Teams whose ID is stable_id("team", openfootball|football_data_uk, name, "World").
-- 230 play, in fixtures or history, in competitions of exactly one country besides
-- continental and international ones, and every provider alias naming a country
-- agrees. 149 carry OpenFootball's country code in their own name ("Arsenal FC (ENG)").
-- Left out (operating database, 2026-12-14): teams with no or several domestic
-- countries and no code, clubs playing in a neighbour's league (Berwick and others), and
-- AS Monaco. The origin country stays World, so admitted ORIGIN_ANCHOR mappings and
-- native continuity are unaffected.
UPDATE football.product_teams t
SET country = v.country, updated_at = statement_timestamp()
FROM (VALUES
    ('e7fdf944-1a88-5d15-b6a7-47bc6a2fc83e'::uuid, 'Algeria'),  -- ASO Chlef
    ('bb2f67c5-42cb-5977-add9-62f2631a8c27'::uuid, 'Algeria'),  -- CR Bélouizdad
    ('1698f324-383b-53b6-9eb6-29ec4a6d8c21'::uuid, 'Algeria'),  -- CS Constantine
    ('a659efd0-925f-589d-8596-abfa21789921'::uuid, 'Algeria'),  -- ES Mostaganem
    ('e6d758b2-1514-5378-be3d-74d2607e86ab'::uuid, 'Algeria'),  -- ES Sétif
    ('1f4eeb8b-985f-51b5-85c5-5057c90b18fc'::uuid, 'Algeria'),  -- JS Kabylie
    ('9eb82cbe-e034-5d53-a939-cfaaf8bfcd04'::uuid, 'Algeria'),  -- JS Saoura
    ('3d85699e-4538-5d97-b198-4378ef2944de'::uuid, 'Algeria'),  -- MC Alger
    ('16c2c30a-e376-5c9f-b461-26fca13b3875'::uuid, 'Algeria'),  -- MC El Bayadh
    ('b9062c93-dcd0-53a6-9e7c-1672c6aaf97b'::uuid, 'Algeria'),  -- MC Oran
    ('fb1ae523-7e50-5794-ab12-c22e92d256b8'::uuid, 'Algeria'),  -- NC Magra
    ('aae1a11b-bcaf-5021-aef7-9eacb32f3036'::uuid, 'Algeria'),  -- Olympique Akbou
    ('684f3977-83d5-5283-af8b-58d391268336'::uuid, 'Algeria'),  -- Paradou AC
    ('53c73fda-8fba-5a09-ac5c-8d619b399f3c'::uuid, 'Algeria'),  -- US Biskra
    ('2eca06f3-9d17-52a3-8df8-fa9e637c9737'::uuid, 'Algeria'),  -- USM Alger
    ('6e7fcfcd-f668-56c6-9d12-7571e9a9fe23'::uuid, 'Algeria'),  -- USM Khenchela
    ('58476920-fa1d-541c-97e2-83a5e3803e9d'::uuid, 'Argentina'),  -- Aldosivi
    ('a09481af-787a-5458-9ed4-162e23e7eddd'::uuid, 'Argentina'),  -- Argentinos Juniors
    ('b875098b-f504-5dce-8033-8434bb3c440c'::uuid, 'Argentina'),  -- Arsenal de Sarandí
    ('dd10cba0-9de4-5c81-8938-9bd78d96e390'::uuid, 'Argentina'),  -- Atlético Tucumán
    ('4a8ea472-d5a6-52fd-8ab5-06a5a84793ab'::uuid, 'Argentina'),  -- Banfield
    ('964c6d49-fb60-566f-b8b3-e1e3edc4fec4'::uuid, 'Argentina'),  -- Barracas Central
    ('e7066aee-f07b-5cc2-a778-91bee51829da'::uuid, 'Argentina'),  -- Belgrano de Córdoba
    ('32f54dd6-775e-5885-9396-d201b4cda321'::uuid, 'Argentina'),  -- Boca Juniors
    ('2cdb2bb9-bb69-50e0-b228-542e4ad89ab9'::uuid, 'Argentina'),  -- CA Boca Juniors (ARG)
    ('308e7056-7e31-5c7b-ad9b-25c84094e135'::uuid, 'Argentina'),  -- CA Central Córdoba (ARG)
    ('9da7b00f-3db4-571b-b9e5-c8ecb241726a'::uuid, 'Argentina'),  -- CA River Plate (ARG)
    ('6e608eef-81b0-5d86-9c26-eba67e586ae5'::uuid, 'Argentina'),  -- CA Talleres (ARG)
    ('55638032-3299-5a6d-a3cb-3e0dcc2eb71c'::uuid, 'Argentina'),  -- CA Vélez Sarsfield (ARG)
    ('dba8f11e-202d-5640-9cf3-c7d8eec21242'::uuid, 'Argentina'),  -- Central Córdoba SdE
    ('15f9c472-1d94-5556-9087-598b0f217490'::uuid, 'Argentina'),  -- Colón de Santa Fe
    ('13e0e816-cd5d-5fd0-90de-92a0983e20b9'::uuid, 'Argentina'),  -- Defensa y Justicia
    ('bd65b313-2bb3-5089-a300-da09f32935b9'::uuid, 'Argentina'),  -- Deportivo Riestra
    ('848e9d96-28fd-5a24-9d4d-9e7053e20a4e'::uuid, 'Argentina'),  -- Estudiantes
    ('926c2c05-e35a-5a2a-af7b-8dca1c7a0142'::uuid, 'Argentina'),  -- Estudiantes de La Plata (ARG)
    ('04e8f65b-dd0d-5372-b1fe-c5d02ae8f56c'::uuid, 'Argentina'),  -- Gimnasia de La Plata
    ('3f0cc051-5bd2-5136-bba9-435c5ae4ef7c'::uuid, 'Argentina'),  -- Godoy Cruz
    ('fcd8c3f8-027d-5d77-9a71-0f8b644c757f'::uuid, 'Argentina'),  -- Huracán
    ('9ae1cea9-5fa1-5766-9141-f980d194d836'::uuid, 'Argentina'),  -- Independiente
    ('54a63cbc-89c2-5d18-bfb0-b35f417479a1'::uuid, 'Argentina'),  -- Independiente Rivadavia
    ('6d03665c-84a7-5438-961e-d3019c324644'::uuid, 'Argentina'),  -- Instituto de Córdoba
    ('c655b277-7838-5bb0-ab7c-c86dd0dcffa5'::uuid, 'Argentina'),  -- Lanús
    ('f1aa96bd-8424-5ad1-b1b6-9cf6ed465f58'::uuid, 'Argentina'),  -- Newell's Old Boys
    ('a7db37b2-2130-588f-b012-5418b85fe80b'::uuid, 'Argentina'),  -- Patronato de Paraná
    ('ac199f7a-45fb-529d-9dd6-a907a32f2993'::uuid, 'Argentina'),  -- Platense
    ('959af51e-1677-530e-9397-a9fa8b8ba45b'::uuid, 'Argentina'),  -- Racing Club
    ('3331dbc6-abc0-5fbe-b91c-d0ebffcf5cfa'::uuid, 'Argentina'),  -- Racing Club (ARG)
    ('a94337d7-4649-5b89-b4de-ff2b91e8ed36'::uuid, 'Argentina'),  -- River Plate
    ('42701a89-6ffb-57f9-8ffc-95e2c1b87899'::uuid, 'Argentina'),  -- Rosario Central
    ('53c4a8c2-5e53-5ad0-a34b-7737f18aeaa4'::uuid, 'Argentina'),  -- San Lorenzo
    ('d265f3cb-7545-5899-bf96-78d4997175e4'::uuid, 'Argentina'),  -- San Martín de San Juan
    ('3881a281-b658-53d3-a0ac-3f1efbe10249'::uuid, 'Argentina'),  -- San Martín de Tucumán
    ('c63ebb78-5f7b-5776-abc5-d5c676307ba8'::uuid, 'Argentina'),  -- Sarmiento de Junín
    ('d4625eb5-47df-52b4-8d70-b1bfc1746d6b'::uuid, 'Argentina'),  -- Talleres de Córdoba
    ('1bd86895-d442-5971-a89b-b631c4a8524f'::uuid, 'Argentina'),  -- Tigre
    ('3c7060b6-63d1-5b2f-93ac-c77cb8b15c88'::uuid, 'Argentina'),  -- Unión de Santa Fe
    ('e3446766-c0e0-5b44-9983-0c26dd3ba077'::uuid, 'Argentina'),  -- Vélez Sarsfield
    ('27bd80e6-afcc-50b3-ad74-9310e863afd4'::uuid, 'Australia'),  -- Adelaide United
    ('d05c315b-94dd-5d96-bece-46374f8c7ff3'::uuid, 'Australia'),  -- Auckland FC
    ('7fdbe04b-033e-5395-bd99-9ad6c6ffc344'::uuid, 'Australia'),  -- Brisbane Roar
    ('924b6a9a-8ca9-5289-a84d-9e418c5dbcc0'::uuid, 'Australia'),  -- Central Coast Mariners
    ('d7e9afe6-06d2-586b-b881-e761013d0f5e'::uuid, 'Australia'),  -- Macarthur FC
    ('aeae7d9c-67b6-51c4-98c2-9e62e481464b'::uuid, 'Australia'),  -- Melbourne City FC
    ('b8f74514-c5e8-5ded-b9dc-ca185cbe798b'::uuid, 'Australia'),  -- Melbourne Victory
    ('19cef8de-d119-5b1f-ae4a-d1a8facd3552'::uuid, 'Australia'),  -- Newcastle United Jets
    ('8a716a4a-189b-52af-b078-6dae3037ca35'::uuid, 'Australia'),  -- Perth Glory
    ('55bfbc83-6d5a-5921-a17e-ad9ac5906a8d'::uuid, 'Australia'),  -- Sydney FC
    ('ab98f1ae-49c9-5dcd-b070-49fc7374856b'::uuid, 'Australia'),  -- Western Sydney Wanderers
    ('42ff3865-4a29-5f1d-9e70-0c333a2d46fe'::uuid, 'Australia'),  -- Western United
    ('d1ccaae0-dfa9-5517-9001-462a5f01f3a5'::uuid, 'Austria'),  -- Austria Wien (AUT)
    ('b69c66f9-3504-57c1-8d8d-90e2b15ff600'::uuid, 'Austria'),  -- FC Red Bull Salzburg (AUT)
    ('d1c815f0-16bd-57f0-ab2d-9caedc13f40a'::uuid, 'Austria'),  -- RB Salzburg (AUT)
    ('18d6e959-e6a5-5b70-83c1-0ae50ffe7305'::uuid, 'Austria'),  -- SK Sturm Graz (AUT)
    ('bbd7a345-02a3-5453-874b-0fb44f131a96'::uuid, 'Azerbaijan'),  -- Qarabağ FK (AZE)
    ('f2465c55-dbc0-5442-ba87-7cf03581034e'::uuid, 'Belarus'),  -- BATE Borisov (BLR)
    ('5cc19858-1105-5621-abac-bb47310cdaf3'::uuid, 'Belgium'),  -- Club Brugge KV (BEL)
    ('ff194b24-5bf5-5326-9e59-58dfbce132b2'::uuid, 'Belgium'),  -- KAA Gent (BEL)
    ('a59aab92-d4b0-5402-9f4f-dddad92de8f8'::uuid, 'Belgium'),  -- KRC Genk (BEL)
    ('2be6ed5a-31c9-5fe3-90b9-7dfd91863726'::uuid, 'Belgium'),  -- RSC Anderlecht (BEL)
    ('329a56db-3a8f-5f04-80e4-ce9e3126ff96'::uuid, 'Bolivia'),  -- CD Blooming (BOL)
    ('dc16ba08-9993-5150-b960-99f04007aa2e'::uuid, 'Bolivia'),  -- Club Bolívar (BOL)
    ('96578160-899d-5ed1-a218-1e894f3738bd'::uuid, 'Bolivia'),  -- Club The Strongest (BOL)
    ('3eb1232b-a06e-53b6-9d2f-ec7114ebf13e'::uuid, 'Bolivia'),  -- San Antonio Bulo Bulo (BOL)
    ('0aa300d3-5df6-54c6-8d5f-c1f6e526760e'::uuid, 'Brazil'),  -- Botafogo FR (BRA)
    ('92aa54dc-2cca-5ba9-b6ba-cea053a3c46b'::uuid, 'Brazil'),  -- CR Flamengo (BRA)
    ('464a1f1c-b5a9-566e-9714-6ea7f5af296c'::uuid, 'Brazil'),  -- EC Bahia (BRA)
    ('45f2f24d-4f1b-555c-a88c-375e5f2fc4ec'::uuid, 'Brazil'),  -- Fortaleza EC (BRA)
    ('615b4de1-f865-5345-928a-18803e9fa2a5'::uuid, 'Brazil'),  -- SC Corinthians Paulista (BRA)
    ('f3cd7321-461f-5506-be5e-7d11a93ef39a'::uuid, 'Brazil'),  -- SC Internacional (BRA)
    ('e7cb40cd-8353-51a7-982d-ed4cc1ddb64c'::uuid, 'Brazil'),  -- SE Palmeiras (BRA)
    ('cef41cff-c863-52d8-8bf0-2268fd9c428c'::uuid, 'Brazil'),  -- São Paulo FC (BRA)
    ('7856e3ab-ee3d-539f-8868-e219d30cb23a'::uuid, 'Bulgaria'),  -- PFC Ludogorets Razgrad (BUL)
    ('f7ddc681-9c78-5f67-bc29-477eef54d136'::uuid, 'Chile'),  -- CD Iquique (CHI)
    ('360ec525-3fc4-516e-9ef2-01828a279c28'::uuid, 'Chile'),  -- CD Nublense (CHI)
    ('094e51ea-1e26-5e80-81f1-ba4ad3c34217'::uuid, 'Chile'),  -- CF Universidad de Chile (CHI)
    ('9c5c82ab-c9d6-512b-af34-76c3ed11af01'::uuid, 'Chile'),  -- CSD Colo-Colo (CHI)
    ('15c83018-fbcc-55ab-b32c-135f3d1fe81d'::uuid, 'China'),  -- Beijing Guoan
    ('a41d0402-a5fc-5b89-bae1-20c4eb22a43f'::uuid, 'China'),  -- Beijing Renhe FC
    ('b9e243b0-b305-59ca-9563-210ec3d78169'::uuid, 'China'),  -- Changchun Yatai
    ('60e2edaa-e8d1-5037-9697-aaf3567a109e'::uuid, 'China'),  -- Chengdu Rongcheng
    ('4533047e-ffd1-5874-891b-43dd61f1ede6'::uuid, 'China'),  -- Chongqing Lifan
    ('b89d9094-069d-5ca4-ae35-05596e0a6af9'::uuid, 'China'),  -- Dalian Pro
    ('17a6af92-f73f-5e0f-84cd-f5aa0797e5e0'::uuid, 'China'),  -- Dalian Yifang FC
    ('7f62ba4f-7938-575b-92bc-73fe1f1885f8'::uuid, 'China'),  -- Dalian Yingbo
    ('34a0e41c-2b86-5196-bc4b-9b2ddd3263c7'::uuid, 'China'),  -- Guangzhou Evergrande
    ('9717f1e5-4fd1-5974-bb12-361e44e8e0e5'::uuid, 'China'),  -- Guangzhou R&F
    ('2ecbea70-6eaa-5511-8e94-d2d55f8a5bcf'::uuid, 'China'),  -- Hebei China Fortune
    ('655ea163-ed17-5c5b-a6f9-8ef43c05a885'::uuid, 'China'),  -- Henan FC
    ('aea60f5e-f2c9-5bc3-8aad-b7fbf6b456ed'::uuid, 'China'),  -- Henan Jianye
    ('7ca2a9b3-b8a4-5d4c-b38c-37902d58a037'::uuid, 'China'),  -- Jiāngsū Sūníng
    ('bf529b82-4f44-5ec9-81f9-d1646c5254ac'::uuid, 'China'),  -- Meizhou Hakka
    ('84872c0d-1e00-5601-9537-19a093fe1c71'::uuid, 'China'),  -- Qingdao Hainiu
    ('c0b72166-0c2f-5f1d-8de8-4f43f54caedd'::uuid, 'China'),  -- Qingdao Huanghai
    ('58bf4897-47b3-5128-9985-e17379f72bc5'::uuid, 'China'),  -- Qingdao West Coast
    ('b2608af4-fb7e-5bac-b27a-036833b6f870'::uuid, 'China'),  -- Shandong Taishan
    ('72a045f6-6164-5855-874b-e44f9176a6bb'::uuid, 'China'),  -- Shanghai Port FC
    ('5de7cebe-0378-5430-94eb-0daae5df82bb'::uuid, 'China'),  -- Shanghai SIPG
    ('a0777a09-81c1-508c-b011-be77f8b73d20'::uuid, 'China'),  -- Shanghai Shenhua
    ('e04a41f3-5abb-546e-afc1-a1104affa9b9'::uuid, 'China'),  -- Shenzhen FC
    ('1cbdc25d-ec4e-5a73-b20d-d74e3f26021a'::uuid, 'China'),  -- Shenzhen Peng City
    ('30b5ffcd-cd80-5890-9c90-3cc76fcaaa16'::uuid, 'China'),  -- Shijiazhuang Ever Bright
    ('e637983b-b42c-513d-bada-c0144a06b7c5'::uuid, 'China'),  -- Tianjin Jinmen Tiger
    ('99d664be-ab94-5089-a6f2-817ba98821a0'::uuid, 'China'),  -- Tianjin Teda
    ('dd4d16b1-a254-59a0-8aea-68e93a350ce5'::uuid, 'China'),  -- Tianjin Tianhai
    ('b7e48016-8ae6-5da2-91fa-be57890a689d'::uuid, 'China'),  -- Wuhan Three Towns
    ('94689d3a-a947-51eb-8577-42e4068aae48'::uuid, 'China'),  -- Wuhan Zall FC
    ('5485c321-118c-554a-8ed1-1ea7116196fb'::uuid, 'China'),  -- Yunnan Yukun
    ('f193bce4-90ab-58fe-867d-6da6120fb5e5'::uuid, 'China'),  -- Zhejiang Professional
    ('8ce2023d-7d9d-5561-9498-13735df1b48d'::uuid, 'Colombia'),  -- Alianza FC
    ('119bbcc2-6ada-59ea-b11d-6ad71f1c0646'::uuid, 'Colombia'),  -- América de Cali
    ('8b4f3f37-0441-5432-b088-380b670704cf'::uuid, 'Colombia'),  -- Atlético Bucaramanga
    ('fdd3a703-4c9d-55dd-bbd5-989ab0b618ac'::uuid, 'Colombia'),  -- Atlético Junior
    ('c4c89e7e-ceb5-5d68-986a-ece017999d4c'::uuid, 'Colombia'),  -- Atlético Nacional
    ('31138631-8b03-5a5f-8c95-2462bfe73c8f'::uuid, 'Colombia'),  -- Boyacá Chicó
    ('13e64307-a6c6-576a-bcfc-a2ebb48dd0fb'::uuid, 'Colombia'),  -- CA Bucaramanga (COL)
    ('761b1d9b-be62-5596-88af-2f15a5384aa4'::uuid, 'Colombia'),  -- CD Tolima (COL)
    ('7eb43656-b78a-590f-b8a4-5bb8a963d59e'::uuid, 'Colombia'),  -- CDC Atlético Nacional (COL)
    ('bf39b322-027a-56c7-8fb7-9592a2ca87ae'::uuid, 'Colombia'),  -- Deportes Tolima
    ('b58a6794-6bb1-5c26-ab58-85581494a744'::uuid, 'Colombia'),  -- Deportivo Cali
    ('49fe9af2-e38a-533e-90e1-0502b4a6adc1'::uuid, 'Colombia'),  -- Deportivo Pasto
    ('3ba91069-9a63-5bd0-9ba2-7a91e49faa1d'::uuid, 'Colombia'),  -- Deportivo Pereira
    ('48c0602c-7432-55a8-a033-ed8e17295b81'::uuid, 'Colombia'),  -- Envigado FC
    ('982d0ab2-4d1f-5244-a64b-19cd02552119'::uuid, 'Colombia'),  -- Fortaleza FC
    ('42cafcd2-13cc-5cc2-80e4-2e211682c14a'::uuid, 'Colombia'),  -- Independiente Medellín
    ('ca1e789a-bb0a-5e66-a1bc-a9c31bc00a96'::uuid, 'Colombia'),  -- Independiente Santa Fe (COL)
    ('d3896579-c1ad-5921-962e-99be7e3831fc'::uuid, 'Colombia'),  -- La Equidad
    ('2c28bc0d-f571-53f2-8b9c-66680df0551d'::uuid, 'Colombia'),  -- Llaneros FC
    ('3b226c83-93b2-567c-b660-fb202b7d4798'::uuid, 'Colombia'),  -- Millonarios
    ('a8c44118-ec73-55e2-84c6-f8eb08266254'::uuid, 'Colombia'),  -- Once Caldas
    ('ae04d2cb-d9ad-517e-97ad-c9d62734c4d1'::uuid, 'Colombia'),  -- Santa Fe
    ('ab52bc1b-a710-5d3c-aca4-f52c62a05af2'::uuid, 'Colombia'),  -- Unión Magdalena
    ('cf8c02c9-6001-57cf-8f40-7909af4d0037'::uuid, 'Colombia'),  -- Águilas Doradas
    ('75adcdff-d9bd-5a15-b478-bfce4a8ad439'::uuid, 'Croatia'),  -- Dinamo Zagreb (CRO)
    ('56d54261-d721-5a5d-b4cc-0c3636463b41'::uuid, 'Croatia'),  -- GNK Dinamo Zagreb (CRO)
    ('2361a853-83e9-52a6-bc4c-f8b62e5e713a'::uuid, 'Cyprus'),  -- APOEL Nikosia (CYP)
    ('51a4de86-2cbe-5440-b2d8-2df503431ef4'::uuid, 'Czech Republic'),  -- AC Sparta Praha (CZE)
    ('78d3034a-60b5-5fb0-bfa5-742f9bc3c3e4'::uuid, 'Czech Republic'),  -- Slavia Praha (CZE)
    ('e4bbac37-4978-52fa-8ed0-5c07a0599344'::uuid, 'Czech Republic'),  -- Viktoria Plzeň (CZE)
    ('af084cff-68da-5fe5-ad73-0c688bc5d579'::uuid, 'Denmark'),  -- FC København (DEN)
    ('59a4128a-5b46-5d31-86ae-50311899103f'::uuid, 'Denmark'),  -- FC Nordsjælland (DEN)
    ('4daf048a-c0f6-56b9-8d5c-e7efef945358'::uuid, 'Ecuador'),  -- Barcelona SC (ECU)
    ('64ab2473-cea1-5ac9-91dc-c1461e41aa7c'::uuid, 'Ecuador'),  -- CAR Independiente del Valle (ECU)
    ('cf61c6ab-9d63-5a5f-a879-f20e668d41cc'::uuid, 'Ecuador'),  -- CSCyD El Nacional (ECU)
    ('63a24113-435f-519c-a2e4-028d5b42ee25'::uuid, 'Ecuador'),  -- LDU de Quito (ECU)
    ('f44e69a8-4745-50b5-b41a-170a17a0c52d'::uuid, 'Egypt'),  -- Al Ahly SC
    ('8460444e-eeb5-59dd-afa5-aa93592843fd'::uuid, 'Egypt'),  -- Al Masry Club
    ('34f7140b-0cad-50a2-a9bc-b67ce2177c4f'::uuid, 'Egypt'),  -- Ceramica Cleopatra
    ('c85d5d27-2271-5277-9a0f-5320047b739c'::uuid, 'Egypt'),  -- ENPPI
    ('30b1fdce-e631-55e3-82ea-9c8711e128f6'::uuid, 'Egypt'),  -- El Gouna
    ('e4667a2a-22ce-55db-8c38-c165baf5e1e0'::uuid, 'Egypt'),  -- Future FC
    ('a7adf1ca-17db-5cbf-93f1-6b21fb7d17bc'::uuid, 'Egypt'),  -- Ghazl Al Mehalla
    ('6766204a-80fd-5854-a277-d22e211c7c42'::uuid, 'Egypt'),  -- Haras El Hodood
    ('d3d13faf-f960-53a1-a1b6-ba598b947d61'::uuid, 'Egypt'),  -- Ismaily
    ('12f0ce07-031f-51fd-a1cc-988bafb7774e'::uuid, 'Egypt'),  -- Ittihad El Iskandary
    ('163ced7c-6186-5c93-848a-51528f576984'::uuid, 'Egypt'),  -- National Bank SC
    ('fe38fe56-4a43-57ba-a6bb-5b8d4cbe2890'::uuid, 'Egypt'),  -- PetroJet FC
    ('c783d802-77fb-5e4a-a64a-57ece8150e52'::uuid, 'Egypt'),  -- Pharco FC
    ('28d6d940-6ca4-50b8-a416-b6705fddf72e'::uuid, 'Egypt'),  -- Pyramids FC
    ('4e33384a-0ade-55f0-838b-58f9eecd847d'::uuid, 'Egypt'),  -- Smouha Sporting Club
    ('75d803d5-36a0-569c-8d9c-13e3777158da'::uuid, 'Egypt'),  -- Tala'ea El Gaish SC
    ('e67596b2-10d3-5a39-b912-c6a4d0a1739c'::uuid, 'Egypt'),  -- ZED FC
    ('e2bec454-3778-5946-ae90-7b190d107a3d'::uuid, 'Egypt'),  -- Zamalek
    ('0ed67b00-96a5-5847-8894-1fcfd6406005'::uuid, 'England'),  -- Arsenal FC (ENG)
    ('3e4ccf10-ce61-5763-9fad-d40121ab7cdc'::uuid, 'England'),  -- Aston Villa FC (ENG)
    ('dfa0e8b3-e435-54fb-af52-eb0072bb558b'::uuid, 'England'),  -- Chelsea FC (ENG)
    ('00fa4506-6b71-55ba-83e1-200ceacbdff5'::uuid, 'England'),  -- Leicester City (ENG)
    ('5646ff4d-a325-56cb-abe6-ee872887c323'::uuid, 'England'),  -- Liverpool FC (ENG)
    ('2fffa5d4-79f1-5aa0-9de4-979332f8dc8b'::uuid, 'England'),  -- Manchester City (ENG)
    ('e322e1ef-4cd7-522f-aaf1-5e50ac1246ff'::uuid, 'England'),  -- Manchester United (ENG)
    ('9cc46e61-b534-5520-979a-e254d9d88004'::uuid, 'England'),  -- Tottenham Hotspur (ENG)
    ('c79329bf-ebf3-5757-83aa-48026c59b570'::uuid, 'France'),  -- AS Monaco (FRA)
    ('634d6709-1a99-52a8-857c-27736ecf31e2'::uuid, 'France'),  -- Lille OSC (FRA)
    ('616445fc-5e8b-5261-a15c-4d7c17ee64b0'::uuid, 'France'),  -- Montpellier HSC (FRA)
    ('79db21c7-9254-5f90-97b3-c0c0c0c11780'::uuid, 'France'),  -- Olympique Lyonnais (FRA)
    ('8797d79d-c8d3-5959-858b-ced76ab3b820'::uuid, 'France'),  -- Olympique Marseille (FRA)
    ('12153d92-ecf6-5b20-af28-740988585978'::uuid, 'France'),  -- Paris Saint-Germain (FRA)
    ('36b76f9d-0120-564a-9f50-afe0a631f0fc'::uuid, 'France'),  -- Stade Brestois 29 (FRA)
    ('2fdc31a0-19c6-5769-8d15-071721332097'::uuid, 'Germany'),  -- 1899 Hoffenheim (GER)
    ('51aa2ac0-dd90-5fa3-8995-dead274412f3'::uuid, 'Germany'),  -- Bayer 04 Leverkusen (GER)
    ('e7668b2f-5c29-5392-96b6-4881fe36adbe'::uuid, 'Germany'),  -- Bayer Leverkusen (GER)
    ('8a4868a3-f2a2-503a-8e98-76fe7bcce9b2'::uuid, 'Germany'),  -- Bayern München (GER)
    ('2bf23a97-98d9-5f14-b08d-58702d67ead7'::uuid, 'Germany'),  -- Bor. Mönchengladbach (GER)
    ('e6ca6fa2-7e69-5d03-814a-8c8c0e2abd4d'::uuid, 'Germany'),  -- Borussia Dortmund (GER)
    ('00b50ef3-3ffb-52e9-9402-bec29bd934f8'::uuid, 'Germany'),  -- FC Schalke 04 (GER)
    ('9f5cb0ee-df2b-5105-b4a1-a0c5fd680e6e'::uuid, 'Germany'),  -- RB Leipzig (GER)
    ('ddf5c13a-3a3e-584c-a629-c12611a5c100'::uuid, 'Germany'),  -- VfB Stuttgart (GER)
    ('6e25b5a4-b5da-5439-9475-cfc9c2c3b2e8'::uuid, 'Germany'),  -- VfL Wolfsburg (GER)
    ('38650695-0473-5e3e-80f8-3cbbbbd60789'::uuid, 'Greece'),  -- AEK Athen (GRE)
    ('65e982e8-0c88-5d9d-ac40-201e6346342b'::uuid, 'Greece'),  -- Olympiakos Piraeus (GRE)
    ('69ae417f-9996-51c1-8bca-2076c7a12657'::uuid, 'Hungary'),  -- Budafoki MTE
    ('b4bf43d6-78d3-5cc8-b92f-ee35ecbff4a1'::uuid, 'Hungary'),  -- Budapest Honvéd
    ('a32bad1e-3dad-590e-b0f0-4720373722d0'::uuid, 'Hungary'),  -- Debreceni VSC
    ('66475e2a-3f26-5077-8c5d-ceb36e08243e'::uuid, 'Hungary'),  -- Diósgyöri VTK
    ('1139e990-5bfe-51e0-b9d9-75b9aa836296'::uuid, 'Hungary'),  -- Fehérvár FC
    ('f2ecac40-f188-5139-bd5f-bfcf31e0c1b6'::uuid, 'Hungary'),  -- Ferencvárosi TC
    ('950b8633-3e53-59df-8ff3-f7d461048158'::uuid, 'Hungary'),  -- Kisvárda FC
    ('828b1e0a-d2dd-53d0-a85c-be165b4de6e1'::uuid, 'Hungary'),  -- MOL Vidi FC
    ('89004e9a-0201-5fee-9dc1-912993f02066'::uuid, 'Hungary'),  -- MTK Budapest
    ('5558290c-39c1-55f6-a8e8-b56f1d1f8cda'::uuid, 'Hungary'),  -- Mezőkövesdi SE
    ('d0778227-f652-56e1-b4ff-eab70311e677'::uuid, 'Hungary'),  -- Paksi SE
    ('8e8eb6d1-8cf1-57e4-9a76-08e0ac16f338'::uuid, 'Hungary'),  -- Puskás FC
    ('30343b32-f2c5-56e0-a63f-74db1c69099f'::uuid, 'Hungary'),  -- Szombathelyi Haladás
    ('fd46e2d0-c77d-5e96-8e4c-1206b931222d'::uuid, 'Hungary'),  -- Zalaegerszegi TE
    ('7dcf9ac7-0da0-586a-8297-9490cad9fbcc'::uuid, 'Hungary'),  -- Újpest FC
    ('d288c57f-cb27-5b13-b355-15b3b7272bda'::uuid, 'Israel'),  -- Maccabi Tel Aviv (ISR)
    ('5429778d-6fab-5e60-8bf0-4f04c0802961'::uuid, 'Italy'),  -- AC Milan (ITA)
    ('fc3a99a1-c617-54e3-8393-5f1d476a571e'::uuid, 'Italy'),  -- AS Roma (ITA)
    ('5eb885dd-d452-5c59-85fb-6b02b139d2a9'::uuid, 'Italy'),  -- Atalanta (ITA)
    ('9979ec0b-d493-51bd-9575-8f5e53aa7d58'::uuid, 'Italy'),  -- Atalanta BC (ITA)
    ('501bb0bd-0568-5b58-873a-8ae08f8ae9db'::uuid, 'Italy'),  -- Bologna FC 1909 (ITA)
    ('4a3d69cd-fbf5-50fd-ba5b-102d2689189a'::uuid, 'Italy'),  -- FC Internazionale Milano (ITA)
    ('fd9446cf-9f58-5a0e-a64e-0f2fa685819f'::uuid, 'Italy'),  -- Inter (ITA)
    ('fc80df35-a8aa-5c43-bd3f-659a062bec9b'::uuid, 'Italy'),  -- Juventus (ITA)
    ('609ea687-ffdf-58f4-98d6-9d72bae7d170'::uuid, 'Italy'),  -- SSC Napoli (ITA)
    ('9d51ce6a-e2a0-5dd2-9105-3be1989cb1d9'::uuid, 'Kazakhstan'),  -- FK Astana (KAZ)
    ('346b5e90-6f7d-524b-87ce-2ec6c012d48d'::uuid, 'Morocco'),  -- COD Meknés
    ('f1d0bf40-9579-5afc-a0db-7ce6a5ec137b'::uuid, 'Morocco'),  -- CR Khemis Zemamra
    ('2307d83c-88de-517e-9356-2ba4ae39989a'::uuid, 'Morocco'),  -- Chabab Mohammédia
    ('acbdd3ec-9d33-5001-9c14-b4322b855a0a'::uuid, 'Morocco'),  -- Difaâ d'el Jadida
    ('99a133d9-de2d-5b6c-b1aa-feb6dfac9ae4'::uuid, 'Morocco'),  -- FAR de Rabat
    ('765eaaee-8e9a-51bd-9bdb-863d482b0a1e'::uuid, 'Morocco'),  -- FUS de Rabat
    ('c187dfe6-186d-5045-b061-c31eadf65acc'::uuid, 'Morocco'),  -- Hassania US Agadir
    ('fb28ec27-d1b3-5e1d-9df9-18c691e90381'::uuid, 'Morocco'),  -- Ittihad Tanger
    ('eb4bf88e-d205-52ab-8c91-30a65e5d51f8'::uuid, 'Morocco'),  -- JS Soualem
    ('42c66f4d-117a-5850-9787-9d01a399679f'::uuid, 'Morocco'),  -- Maghrib de Fès
    ('d1308741-719f-5b6f-8985-ef67250d4848'::uuid, 'Morocco'),  -- Moghreb de Tétouan
    ('98811c64-c3ab-5caa-b9bf-c4ec7aaddb54'::uuid, 'Morocco'),  -- Olympique de Safi
    ('7b1e6186-3216-5782-bbb7-1f5bfaf62938'::uuid, 'Morocco'),  -- RS Berkane
    ('d8ac95f8-7d2f-5454-b0c1-48bf37954134'::uuid, 'Morocco'),  -- Raja Casablanca
    ('0c07d8a8-8f25-54bd-9861-c9a06f8f5cd7'::uuid, 'Morocco'),  -- Union de Touarga
    ('7efe1f17-f990-510b-aad5-a2ea631c2e18'::uuid, 'Morocco'),  -- Wydad AC
    ('c05d6162-d4b6-5958-b1ae-a9a8df0c985e'::uuid, 'Netherlands'),  -- AFC Ajax (NED)
    ('d9972fd0-0314-5662-80cd-fce115df522f'::uuid, 'Netherlands'),  -- Feyenoord (NED)
    ('0b4d856a-8266-5f47-9a1b-1d25838afc8b'::uuid, 'Netherlands'),  -- Feyenoord Rotterdam (NED)
    ('a601bcc4-123c-5e24-aada-22eb1c14a471'::uuid, 'Netherlands'),  -- PSV (NED)
    ('6cdfc85d-32a2-5a6f-bb59-46d4dd554a5a'::uuid, 'Netherlands'),  -- PSV Eindhoven (NED)
    ('19926fb8-a3e7-510f-b163-af248a3f4163'::uuid, 'Paraguay'),  -- Club Cerro Porteño (PAR)
    ('0f8a37cb-1dcb-56cc-acd3-bd408263db28'::uuid, 'Paraguay'),  -- Club Libertad Asuncion (PAR)
    ('1739fd8d-fb72-51d1-8d54-d71cf5ffc266'::uuid, 'Paraguay'),  -- Club Nacional (PAR)
    ('11a63fbf-e6c9-567d-9bd0-358ed1cfcac5'::uuid, 'Paraguay'),  -- Olimpia Asuncion (PAR)
    ('2d25d9e2-dc7b-5e37-9f02-e394c5030470'::uuid, 'Peru'),  -- CS Cristal (PER)
    ('5ccd9051-f72c-5c79-bc30-84d3d59e3d44'::uuid, 'Peru'),  -- Club Alianza Lima (PER)
    ('7db5d3a4-48e8-5497-a901-d0f140915103'::uuid, 'Peru'),  -- Club Universitario de Deportes (PER)
    ('0eedb72e-14ec-5cba-8371-ab39383cbfa4'::uuid, 'Peru'),  -- FBC Melgar (PER)
    ('5f452601-cf38-552b-8ffd-51b27587a5c4'::uuid, 'Poland'),  -- Legia Warszawa (POL)
    ('ea901f55-a2f6-53f3-9ca7-515f436e0408'::uuid, 'Portugal'),  -- FC Porto (POR)
    ('e80e2a09-bda1-5c28-8ba1-1616c5d4ae72'::uuid, 'Portugal'),  -- SL Benfica (POR)
    ('90e96c1f-738a-5bdd-aea5-dba2dc2de6bd'::uuid, 'Portugal'),  -- Sport Lisboa e Benfica (POR)
    ('d897f609-0182-5d98-8455-bb050a6758e7'::uuid, 'Portugal'),  -- Sporting Braga (POR)
    ('bac1a3cf-877b-5ba8-9aab-8b69670dc780'::uuid, 'Portugal'),  -- Sporting CP (POR)
    ('4863d326-ffa8-54ec-bf4a-819b97352d90'::uuid, 'Portugal'),  -- Sporting Clube de Portugal (POR)
    ('afca69f1-1623-57da-9b0d-ba4e6ef55f1a'::uuid, 'Romania'),  -- CFR Cluj (ROU)
    ('871a2921-de78-5089-8d9f-9c755d546f01'::uuid, 'Romania'),  -- FC Steaua Bucureşti (ROU)
    ('e0a0ce86-7db9-5c61-bc62-c6d8b99c2dec'::uuid, 'Romania'),  -- Oţelul Galaţi (ROU)
    ('5969ec21-6396-5416-bce1-0b55fb17daac'::uuid, 'Russia'),  -- CSKA Moskva (RUS)
    ('f89d80e0-340f-5baa-9ede-22b226e10e8e'::uuid, 'Russia'),  -- FK Rostov (RUS)
    ('b5dd9e0e-6d91-5d32-9b73-e049932e0ca9'::uuid, 'Russia'),  -- Lokomotiv Moskva (RUS)
    ('fb47f648-2e60-5473-94a0-882c156ea8da'::uuid, 'Russia'),  -- Spartak Moskva (RUS)
    ('d7170fbd-7ca4-572a-b6f6-b486dd0c568f'::uuid, 'Russia'),  -- Zenit St. Petersburg (RUS)
    ('5b2de215-0535-528e-8e9b-5d4de5adf466'::uuid, 'Scotland'),  -- Airdrie
    ('4dcd62b3-e174-5ea0-add6-5d6cf6202a6e'::uuid, 'Scotland'),  -- Airdrie Utd
    ('08d8b042-e740-5d24-b06d-bc83aad6d8d3'::uuid, 'Scotland'),  -- Albion Rvs
    ('38dbf69f-513c-5b4f-99b3-c5b8d56acf43'::uuid, 'Scotland'),  -- Alloa
    ('ef113d64-ce47-5ce6-aa6b-8eea1d754916'::uuid, 'Scotland'),  -- Annan Athletic
    ('1dc83978-1241-53a0-a771-16e546f6a567'::uuid, 'Scotland'),  -- Arbroath
    ('2b566a39-ec5d-538b-ae2d-b565fcc5dd3b'::uuid, 'Scotland'),  -- Ayr
    ('50f4c343-046b-5481-8318-ab736cc3b094'::uuid, 'Scotland'),  -- Bonnyrigg Rose
    ('e543ae09-78ce-5827-b5d1-c6840a8a88f7'::uuid, 'Scotland'),  -- Brechin
    ('cfc3fefd-7b51-5533-82b1-1fa8992830c0'::uuid, 'Scotland'),  -- Celtic FC (SCO)
    ('dfac365d-03e2-51f1-9aad-799b56c69fc3'::uuid, 'Scotland'),  -- Clyde
    ('13cd2a72-6d1d-5ce9-838c-3c1f32206b49'::uuid, 'Scotland'),  -- Clydebank
    ('5cb8bc44-705e-58e2-8e9d-b1ddb8201a2c'::uuid, 'Scotland'),  -- Cove Rangers
    ('16c3ac53-0171-5e62-b2d7-70758698eff7'::uuid, 'Scotland'),  -- Cowdenbeath
    ('9ddd3806-9033-5ccc-8c2c-e5d02e8bafaa'::uuid, 'Scotland'),  -- Dumbarton
    ('7b47eae4-2404-510e-89b6-44bfc65e12dc'::uuid, 'Scotland'),  -- East Fife
    ('be08b654-fd29-57c8-bc85-de9470ddbfcf'::uuid, 'Scotland'),  -- East Kilbride
    ('7fd73d77-82d6-5416-a030-4f452a057b10'::uuid, 'Scotland'),  -- East Stirling
    ('3cf98ddc-bab5-5c3d-b7b9-61cb30a21074'::uuid, 'Scotland'),  -- Edinburgh City
    ('20193503-8d8b-5a21-bc05-a2dfca78627c'::uuid, 'Scotland'),  -- Elgin
    ('7a2579f6-aef9-573e-8693-ded028bb422e'::uuid, 'Scotland'),  -- FC Edinburgh
    ('f2c099cf-2e1e-5548-93bf-d95a2496e5c2'::uuid, 'Scotland'),  -- Falkirk
    ('d3bb2f86-9d6a-5850-b4c4-d550015716c6'::uuid, 'Scotland'),  -- Forfar
    ('8f3ad23b-8033-53e0-8077-c6131360bba0'::uuid, 'Scotland'),  -- Gretna
    ('bf3c185b-9bee-510b-9e86-5f49bc5808c5'::uuid, 'Scotland'),  -- Hamilton
    ('b71255ec-d72c-5eba-b7de-31b9f3aaeccc'::uuid, 'Scotland'),  -- Inverness C
    ('27e06111-4681-5f39-aaec-34333ce2508b'::uuid, 'Scotland'),  -- Kelty Hearts
    ('f814b078-0308-5996-8819-8428d988123c'::uuid, 'Scotland'),  -- Livingston
    ('fb646e41-d479-5a06-9ec4-58379f07dba0'::uuid, 'Scotland'),  -- Montrose
    ('df5014b6-1362-57fe-891e-c66b3fa702e3'::uuid, 'Scotland'),  -- Morton
    ('fba5be4d-a1d8-5704-b30e-c12d9b3d22f1'::uuid, 'Scotland'),  -- Partick
    ('9929afdf-3391-53b1-b6bd-729f6bdd3b87'::uuid, 'Scotland'),  -- Peterhead
    ('28eeee93-2556-59bb-ae6d-92e2f969a815'::uuid, 'Scotland'),  -- Queen of Sth
    ('1ab37fda-7f51-5a3d-ba80-31ca40695113'::uuid, 'Scotland'),  -- Queens Park
    ('9f8b6db1-d3b3-5db9-97be-2150506af8ba'::uuid, 'Scotland'),  -- Raith
    ('283f88d4-462a-56d8-a91e-2c37672e39a2'::uuid, 'Scotland'),  -- Raith Rvs
    ('f43e0dbd-0d1c-527e-894c-1bb4240ef8a8'::uuid, 'Scotland'),  -- Ross County
    ('29c98c66-6d9c-5c10-a971-2dbbeb8abc7c'::uuid, 'Scotland'),  -- Spartans
    ('b04f9521-625f-5127-bf31-c3c04e51a30a'::uuid, 'Scotland'),  -- Stenhousemuir
    ('5b428309-48ee-5e99-85ca-0de329242bc6'::uuid, 'Scotland'),  -- Stirling
    ('3788030d-951e-5f58-87b3-8bdb73328490'::uuid, 'Scotland'),  -- Stranraer
    ('fa3d7785-8ca3-5b73-8318-927dd1d044c3'::uuid, 'Serbia'),  -- Crvena Zvezda (SRB)
    ('f11f8fc7-0925-5f34-a542-f81bf14962f5'::uuid, 'Serbia'),  -- FK Crvena Zvezda (SRB)
    ('02bdba4c-b53c-50b8-a869-57b44b6b1bed'::uuid, 'Slovakia'),  -- ŠK Slovan Bratislava (SVK)
    ('85c9279b-825b-5de6-8446-ab483dbb3bf6'::uuid, 'Slovenia'),  -- NK Maribor (SVN)
    ('0f838342-4c21-5cfe-8676-4bb63558feb9'::uuid, 'Spain'),  -- Athletic Club (ESP)
    ('96c14026-1224-5543-9bc4-535244b83a1b'::uuid, 'Spain'),  -- Atlético Madrid (ESP)
    ('5a936c7d-b4ca-56bf-9702-a9e2cb2f0f39'::uuid, 'Spain'),  -- Club Atlético de Madrid (ESP)
    ('0dc9c70c-c10c-5196-a1a7-66594dc2ab59'::uuid, 'Spain'),  -- FC Barcelona (ESP)
    ('452cf622-a5c8-5d55-922b-0b5591e52a91'::uuid, 'Spain'),  -- Girona FC (ESP)
    ('7faff98e-6778-5f3f-bd57-9cd6b98dcf4d'::uuid, 'Spain'),  -- Málaga CF (ESP)
    ('d9c6fe9e-8610-56cc-bf6d-343aaf428e81'::uuid, 'Spain'),  -- Real Madrid (ESP)
    ('8cfbfc15-c04d-5ffa-8817-e2d56d09d201'::uuid, 'Spain'),  -- Real Sociedad (ESP)
    ('aa3e1c98-9b3e-5573-8a4e-b432bb8ad6a8'::uuid, 'Spain'),  -- Sevilla FC (ESP)
    ('9e8d33e5-bff9-51b4-b06a-bbe57d639bfc'::uuid, 'Spain'),  -- Valencia CF (ESP)
    ('85a47d98-ec4f-539c-8483-54809a2bec59'::uuid, 'Spain'),  -- Villarreal CF (ESP)
    ('1c78e5ab-0f7e-5058-9c4c-22618698d0c6'::uuid, 'Sweden'),  -- Malmö FF (SWE)
    ('e47023e2-6d78-5681-9da1-dfc21fccfe5f'::uuid, 'Switzerland'),  -- BSC Young Boys (SUI)
    ('122277b7-b2ba-5540-b2e5-f7cfa1582328'::uuid, 'Switzerland'),  -- FC Basel 1893 (SUI)
    ('715e9031-7c70-55ca-8065-6a88dd0a3a35'::uuid, 'Turkey'),  -- Beşiktaş (TUR)
    ('ecadc8e7-a426-597d-aeda-f5b8614b63e9'::uuid, 'Turkey'),  -- Galatasaray (TUR)
    ('af3aaf31-2236-56ed-8858-0f7bf54ad2d1'::uuid, 'Turkey'),  -- Trabzonspor (TUR)
    ('b6e61dd6-f6aa-511d-b8d6-fa52a5ed237a'::uuid, 'USA'),  -- Atlanta United FC
    ('26b38449-2b77-5ade-b30d-f0a5b49c7cca'::uuid, 'USA'),  -- Austin FC
    ('46bf93ec-cdc2-5b44-a702-a15bdc442b7d'::uuid, 'USA'),  -- Charlotte FC
    ('f02601d7-96b2-5eeb-892f-42948f4f3bc0'::uuid, 'USA'),  -- Chicago Fire
    ('5d9d3e22-de5d-51d8-904d-ec407379b564'::uuid, 'USA'),  -- Colorado Rapids
    ('c7c8fe84-c2a5-5e18-8d85-69a68e11a295'::uuid, 'USA'),  -- Columbus Crew
    ('05fcf4f0-a7fb-54cb-bf03-34956e530e93'::uuid, 'USA'),  -- D.C. United
    ('b39a84ba-20ce-5172-984f-eb846ce07a59'::uuid, 'USA'),  -- FC Cincinnati
    ('832df2d0-125d-5861-b04f-b0e713a45e2e'::uuid, 'USA'),  -- FC Dallas
    ('15da5b20-8563-5792-997c-dfae137a027c'::uuid, 'USA'),  -- Houston Dynamo
    ('16cfb421-c2d0-5070-bb54-02e0a15c370b'::uuid, 'USA'),  -- Inter Miami CF
    ('26d253ae-7b44-56fd-b5f9-01f743dbf8f8'::uuid, 'USA'),  -- Los Angeles FC
    ('2860d2c4-23ac-5ba8-9eb1-90a67153ea41'::uuid, 'USA'),  -- Los Angeles Galaxy
    ('d8404e8e-ce9c-51c1-a54f-db5da3c200a3'::uuid, 'USA'),  -- Minnesota United FC
    ('e9a77e3f-918d-5e61-a238-abfcd32fe9b9'::uuid, 'USA'),  -- Nashville SC
    ('43a7d06d-094c-5920-90fe-89deddbb12e2'::uuid, 'USA'),  -- New England Revolution
    ('ec0a11bd-f4bc-55e3-960c-14e2db499e7a'::uuid, 'USA'),  -- New York City FC
    ('205f5f7f-4ea3-5f1d-b9dc-ce392d18305e'::uuid, 'USA'),  -- New York RB
    ('4359ca15-f159-5fbd-a405-e2a6c5759744'::uuid, 'USA'),  -- Orlando City
    ('6f7a1611-d341-5e32-8dd5-f5779ae0471e'::uuid, 'USA'),  -- Philadelphia Union
    ('3d0d399e-b81d-5a3d-a294-28ca6646b355'::uuid, 'USA'),  -- Portland Timbers
    ('69675219-f9cf-57dc-9c34-8a8bdcc61c86'::uuid, 'USA'),  -- Real Salt Lake
    ('3f995ceb-b8df-5bce-9513-328c06adda77'::uuid, 'USA'),  -- San Diego FC
    ('8fcbb9a0-536a-5fd6-b62b-7932c3bd7869'::uuid, 'USA'),  -- San Jose Earthquakes
    ('68fe9f50-9b88-5adc-8a34-322e1676049f'::uuid, 'USA'),  -- Seattle Sounders
    ('664fb368-a355-54bc-aab3-287f3b13fcd0'::uuid, 'USA'),  -- Sporting Kansas City
    ('cb051cae-cb6a-5e12-a8d4-f5b683b9f3bd'::uuid, 'USA'),  -- St. Louis City SC
    ('b0729c30-3fd9-564a-b092-0bd6fc8ceee4'::uuid, 'Ukraine'),  -- Dinamo Kiev (UKR)
    ('1d148dcd-ab25-588c-86bf-3f312acc7d5a'::uuid, 'Ukraine'),  -- FK Shakhtar Donetsk (UKR)
    ('6362ca34-f47d-5d5c-a295-e9dcc7150a36'::uuid, 'Ukraine'),  -- Shakhtar Donetsk (UKR)
    ('1c31363f-d4bb-5f68-b89d-d758a3cf55d6'::uuid, 'Uruguay'),  -- CA Boston River (URU)
    ('7c8ca99c-a44a-5ed8-ba8e-d875db23af6b'::uuid, 'Uruguay'),  -- CA Peñarol (URU)
    ('b8792fd3-7e49-56f4-bbcd-bd30b33a2e9e'::uuid, 'Uruguay'),  -- Club Nacional de Football (URU)
    ('59f8c029-e9d3-5035-9e78-8ed975a1230f'::uuid, 'Uruguay'),  -- Defensor SC (URU)
    ('da2b61fc-9b1c-579c-9d0e-f05f1618a56e'::uuid, 'Venezuela'),  -- Carabobo FC (VEN)
    ('5a847d80-62a1-5303-8966-79beb86f75f3'::uuid, 'Venezuela'),  -- Deportivo Táchira FC (VEN)
    ('1c106e83-e1dd-5121-a33a-be0836842004'::uuid, 'Venezuela'),  -- Monagas SC (VEN)
    ('45224536-1bc4-5284-8f99-0bad95ffdf93'::uuid, 'Venezuela')  -- Universidad Central de Venezuela FC (VEN)
) v(team_id, country)
WHERE t.team_id = v.team_id AND t.country = 'World' AND t.origin_country = 'World';

-- +goose Down
UPDATE football.product_teams t
SET country = 'World', updated_at = statement_timestamp()
FROM (VALUES
    ('e7fdf944-1a88-5d15-b6a7-47bc6a2fc83e'::uuid, 'Algeria'),
    ('bb2f67c5-42cb-5977-add9-62f2631a8c27'::uuid, 'Algeria'),
    ('1698f324-383b-53b6-9eb6-29ec4a6d8c21'::uuid, 'Algeria'),
    ('a659efd0-925f-589d-8596-abfa21789921'::uuid, 'Algeria'),
    ('e6d758b2-1514-5378-be3d-74d2607e86ab'::uuid, 'Algeria'),
    ('1f4eeb8b-985f-51b5-85c5-5057c90b18fc'::uuid, 'Algeria'),
    ('9eb82cbe-e034-5d53-a939-cfaaf8bfcd04'::uuid, 'Algeria'),
    ('3d85699e-4538-5d97-b198-4378ef2944de'::uuid, 'Algeria'),
    ('16c2c30a-e376-5c9f-b461-26fca13b3875'::uuid, 'Algeria'),
    ('b9062c93-dcd0-53a6-9e7c-1672c6aaf97b'::uuid, 'Algeria'),
    ('fb1ae523-7e50-5794-ab12-c22e92d256b8'::uuid, 'Algeria'),
    ('aae1a11b-bcaf-5021-aef7-9eacb32f3036'::uuid, 'Algeria'),
    ('684f3977-83d5-5283-af8b-58d391268336'::uuid, 'Algeria'),
    ('53c73fda-8fba-5a09-ac5c-8d619b399f3c'::uuid, 'Algeria'),
    ('2eca06f3-9d17-52a3-8df8-fa9e637c9737'::uuid, 'Algeria'),
    ('6e7fcfcd-f668-56c6-9d12-7571e9a9fe23'::uuid, 'Algeria'),
    ('58476920-fa1d-541c-97e2-83a5e3803e9d'::uuid, 'Argentina'),
    ('a09481af-787a-5458-9ed4-162e23e7eddd'::uuid, 'Argentina'),
    ('b875098b-f504-5dce-8033-8434bb3c440c'::uuid, 'Argentina'),
    ('dd10cba0-9de4-5c81-8938-9bd78d96e390'::uuid, 'Argentina'),
    ('4a8ea472-d5a6-52fd-8ab5-06a5a84793ab'::uuid, 'Argentina'),
    ('964c6d49-fb60-566f-b8b3-e1e3edc4fec4'::uuid, 'Argentina'),
    ('e7066aee-f07b-5cc2-a778-91bee51829da'::uuid, 'Argentina'),
    ('32f54dd6-775e-5885-9396-d201b4cda321'::uuid, 'Argentina'),
    ('2cdb2bb9-bb69-50e0-b228-542e4ad89ab9'::uuid, 'Argentina'),
    ('308e7056-7e31-5c7b-ad9b-25c84094e135'::uuid, 'Argentina'),
    ('9da7b00f-3db4-571b-b9e5-c8ecb241726a'::uuid, 'Argentina'),
    ('6e608eef-81b0-5d86-9c26-eba67e586ae5'::uuid, 'Argentina'),
    ('55638032-3299-5a6d-a3cb-3e0dcc2eb71c'::uuid, 'Argentina'),
    ('dba8f11e-202d-5640-9cf3-c7d8eec21242'::uuid, 'Argentina'),
    ('15f9c472-1d94-5556-9087-598b0f217490'::uuid, 'Argentina'),
    ('13e0e816-cd5d-5fd0-90de-92a0983e20b9'::uuid, 'Argentina'),
    ('bd65b313-2bb3-5089-a300-da09f32935b9'::uuid, 'Argentina'),
    ('848e9d96-28fd-5a24-9d4d-9e7053e20a4e'::uuid, 'Argentina'),
    ('926c2c05-e35a-5a2a-af7b-8dca1c7a0142'::uuid, 'Argentina'),
    ('04e8f65b-dd0d-5372-b1fe-c5d02ae8f56c'::uuid, 'Argentina'),
    ('3f0cc051-5bd2-5136-bba9-435c5ae4ef7c'::uuid, 'Argentina'),
    ('fcd8c3f8-027d-5d77-9a71-0f8b644c757f'::uuid, 'Argentina'),
    ('9ae1cea9-5fa1-5766-9141-f980d194d836'::uuid, 'Argentina'),
    ('54a63cbc-89c2-5d18-bfb0-b35f417479a1'::uuid, 'Argentina'),
    ('6d03665c-84a7-5438-961e-d3019c324644'::uuid, 'Argentina'),
    ('c655b277-7838-5bb0-ab7c-c86dd0dcffa5'::uuid, 'Argentina'),
    ('f1aa96bd-8424-5ad1-b1b6-9cf6ed465f58'::uuid, 'Argentina'),
    ('a7db37b2-2130-588f-b012-5418b85fe80b'::uuid, 'Argentina'),
    ('ac199f7a-45fb-529d-9dd6-a907a32f2993'::uuid, 'Argentina'),
    ('959af51e-1677-530e-9397-a9fa8b8ba45b'::uuid, 'Argentina'),
    ('3331dbc6-abc0-5fbe-b91c-d0ebffcf5cfa'::uuid, 'Argentina'),
    ('a94337d7-4649-5b89-b4de-ff2b91e8ed36'::uuid, 'Argentina'),
    ('42701a89-6ffb-57f9-8ffc-95e2c1b87899'::uuid, 'Argentina'),
    ('53c4a8c2-5e53-5ad0-a34b-7737f18aeaa4'::uuid, 'Argentina'),
    ('d265f3cb-7545-5899-bf96-78d4997175e4'::uuid, 'Argentina'),
    ('3881a281-b658-53d3-a0ac-3f1efbe10249'::uuid, 'Argentina'),
    ('c63ebb78-5f7b-5776-abc5-d5c676307ba8'::uuid, 'Argentina'),
    ('d4625eb5-47df-52b4-8d70-b1bfc1746d6b'::uuid, 'Argentina'),
    ('1bd86895-d442-5971-a89b-b631c4a8524f'::uuid, 'Argentina'),
    ('3c7060b6-63d1-5b2f-93ac-c77cb8b15c88'::uuid, 'Argentina'),
    ('e3446766-c0e0-5b44-9983-0c26dd3ba077'::uuid, 'Argentina'),
    ('27bd80e6-afcc-50b3-ad74-9310e863afd4'::uuid, 'Australia'),
    ('d05c315b-94dd-5d96-bece-46374f8c7ff3'::uuid, 'Australia'),
    ('7fdbe04b-033e-5395-bd99-9ad6c6ffc344'::uuid, 'Australia'),
    ('924b6a9a-8ca9-5289-a84d-9e418c5dbcc0'::uuid, 'Australia'),
    ('d7e9afe6-06d2-586b-b881-e761013d0f5e'::uuid, 'Australia'),
    ('aeae7d9c-67b6-51c4-98c2-9e62e481464b'::uuid, 'Australia'),
    ('b8f74514-c5e8-5ded-b9dc-ca185cbe798b'::uuid, 'Australia'),
    ('19cef8de-d119-5b1f-ae4a-d1a8facd3552'::uuid, 'Australia'),
    ('8a716a4a-189b-52af-b078-6dae3037ca35'::uuid, 'Australia'),
    ('55bfbc83-6d5a-5921-a17e-ad9ac5906a8d'::uuid, 'Australia'),
    ('ab98f1ae-49c9-5dcd-b070-49fc7374856b'::uuid, 'Australia'),
    ('42ff3865-4a29-5f1d-9e70-0c333a2d46fe'::uuid, 'Australia'),
    ('d1ccaae0-dfa9-5517-9001-462a5f01f3a5'::uuid, 'Austria'),
    ('b69c66f9-3504-57c1-8d8d-90e2b15ff600'::uuid, 'Austria'),
    ('d1c815f0-16bd-57f0-ab2d-9caedc13f40a'::uuid, 'Austria'),
    ('18d6e959-e6a5-5b70-83c1-0ae50ffe7305'::uuid, 'Austria'),
    ('bbd7a345-02a3-5453-874b-0fb44f131a96'::uuid, 'Azerbaijan'),
    ('f2465c55-dbc0-5442-ba87-7cf03581034e'::uuid, 'Belarus'),
    ('5cc19858-1105-5621-abac-bb47310cdaf3'::uuid, 'Belgium'),
    ('ff194b24-5bf5-5326-9e59-58dfbce132b2'::uuid, 'Belgium'),
    ('a59aab92-d4b0-5402-9f4f-dddad92de8f8'::uuid, 'Belgium'),
    ('2be6ed5a-31c9-5fe3-90b9-7dfd91863726'::uuid, 'Belgium'),
    ('329a56db-3a8f-5f04-80e4-ce9e3126ff96'::uuid, 'Bolivia'),
    ('dc16ba08-9993-5150-b960-99f04007aa2e'::uuid, 'Bolivia'),
    ('96578160-899d-5ed1-a218-1e894f3738bd'::uuid, 'Bolivia'),
    ('3eb1232b-a06e-53b6-9d2f-ec7114ebf13e'::uuid, 'Bolivia'),
    ('0aa300d3-5df6-54c6-8d5f-c1f6e526760e'::uuid, 'Brazil'),
    ('92aa54dc-2cca-5ba9-b6ba-cea053a3c46b'::uuid, 'Brazil'),
    ('464a1f1c-b5a9-566e-9714-6ea7f5af296c'::uuid, 'Brazil'),
    ('45f2f24d-4f1b-555c-a88c-375e5f2fc4ec'::uuid, 'Brazil'),
    ('615b4de1-f865-5345-928a-18803e9fa2a5'::uuid, 'Brazil'),
    ('f3cd7321-461f-5506-be5e-7d11a93ef39a'::uuid, 'Brazil'),
    ('e7cb40cd-8353-51a7-982d-ed4cc1ddb64c'::uuid, 'Brazil'),
    ('cef41cff-c863-52d8-8bf0-2268fd9c428c'::uuid, 'Brazil'),
    ('7856e3ab-ee3d-539f-8868-e219d30cb23a'::uuid, 'Bulgaria'),
    ('f7ddc681-9c78-5f67-bc29-477eef54d136'::uuid, 'Chile'),
    ('360ec525-3fc4-516e-9ef2-01828a279c28'::uuid, 'Chile'),
    ('094e51ea-1e26-5e80-81f1-ba4ad3c34217'::uuid, 'Chile'),
    ('9c5c82ab-c9d6-512b-af34-76c3ed11af01'::uuid, 'Chile'),
    ('15c83018-fbcc-55ab-b32c-135f3d1fe81d'::uuid, 'China'),
    ('a41d0402-a5fc-5b89-bae1-20c4eb22a43f'::uuid, 'China'),
    ('b9e243b0-b305-59ca-9563-210ec3d78169'::uuid, 'China'),
    ('60e2edaa-e8d1-5037-9697-aaf3567a109e'::uuid, 'China'),
    ('4533047e-ffd1-5874-891b-43dd61f1ede6'::uuid, 'China'),
    ('b89d9094-069d-5ca4-ae35-05596e0a6af9'::uuid, 'China'),
    ('17a6af92-f73f-5e0f-84cd-f5aa0797e5e0'::uuid, 'China'),
    ('7f62ba4f-7938-575b-92bc-73fe1f1885f8'::uuid, 'China'),
    ('34a0e41c-2b86-5196-bc4b-9b2ddd3263c7'::uuid, 'China'),
    ('9717f1e5-4fd1-5974-bb12-361e44e8e0e5'::uuid, 'China'),
    ('2ecbea70-6eaa-5511-8e94-d2d55f8a5bcf'::uuid, 'China'),
    ('655ea163-ed17-5c5b-a6f9-8ef43c05a885'::uuid, 'China'),
    ('aea60f5e-f2c9-5bc3-8aad-b7fbf6b456ed'::uuid, 'China'),
    ('7ca2a9b3-b8a4-5d4c-b38c-37902d58a037'::uuid, 'China'),
    ('bf529b82-4f44-5ec9-81f9-d1646c5254ac'::uuid, 'China'),
    ('84872c0d-1e00-5601-9537-19a093fe1c71'::uuid, 'China'),
    ('c0b72166-0c2f-5f1d-8de8-4f43f54caedd'::uuid, 'China'),
    ('58bf4897-47b3-5128-9985-e17379f72bc5'::uuid, 'China'),
    ('b2608af4-fb7e-5bac-b27a-036833b6f870'::uuid, 'China'),
    ('72a045f6-6164-5855-874b-e44f9176a6bb'::uuid, 'China'),
    ('5de7cebe-0378-5430-94eb-0daae5df82bb'::uuid, 'China'),
    ('a0777a09-81c1-508c-b011-be77f8b73d20'::uuid, 'China'),
    ('e04a41f3-5abb-546e-afc1-a1104affa9b9'::uuid, 'China'),
    ('1cbdc25d-ec4e-5a73-b20d-d74e3f26021a'::uuid, 'China'),
    ('30b5ffcd-cd80-5890-9c90-3cc76fcaaa16'::uuid, 'China'),
    ('e637983b-b42c-513d-bada-c0144a06b7c5'::uuid, 'China'),
    ('99d664be-ab94-5089-a6f2-817ba98821a0'::uuid, 'China'),
    ('dd4d16b1-a254-59a0-8aea-68e93a350ce5'::uuid, 'China'),
    ('b7e48016-8ae6-5da2-91fa-be57890a689d'::uuid, 'China'),
    ('94689d3a-a947-51eb-8577-42e4068aae48'::uuid, 'China'),
    ('5485c321-118c-554a-8ed1-1ea7116196fb'::uuid, 'China'),
    ('f193bce4-90ab-58fe-867d-6da6120fb5e5'::uuid, 'China'),
    ('8ce2023d-7d9d-5561-9498-13735df1b48d'::uuid, 'Colombia'),
    ('119bbcc2-6ada-59ea-b11d-6ad71f1c0646'::uuid, 'Colombia'),
    ('8b4f3f37-0441-5432-b088-380b670704cf'::uuid, 'Colombia'),
    ('fdd3a703-4c9d-55dd-bbd5-989ab0b618ac'::uuid, 'Colombia'),
    ('c4c89e7e-ceb5-5d68-986a-ece017999d4c'::uuid, 'Colombia'),
    ('31138631-8b03-5a5f-8c95-2462bfe73c8f'::uuid, 'Colombia'),
    ('13e64307-a6c6-576a-bcfc-a2ebb48dd0fb'::uuid, 'Colombia'),
    ('761b1d9b-be62-5596-88af-2f15a5384aa4'::uuid, 'Colombia'),
    ('7eb43656-b78a-590f-b8a4-5bb8a963d59e'::uuid, 'Colombia'),
    ('bf39b322-027a-56c7-8fb7-9592a2ca87ae'::uuid, 'Colombia'),
    ('b58a6794-6bb1-5c26-ab58-85581494a744'::uuid, 'Colombia'),
    ('49fe9af2-e38a-533e-90e1-0502b4a6adc1'::uuid, 'Colombia'),
    ('3ba91069-9a63-5bd0-9ba2-7a91e49faa1d'::uuid, 'Colombia'),
    ('48c0602c-7432-55a8-a033-ed8e17295b81'::uuid, 'Colombia'),
    ('982d0ab2-4d1f-5244-a64b-19cd02552119'::uuid, 'Colombia'),
    ('42cafcd2-13cc-5cc2-80e4-2e211682c14a'::uuid, 'Colombia'),
    ('ca1e789a-bb0a-5e66-a1bc-a9c31bc00a96'::uuid, 'Colombia'),
    ('d3896579-c1ad-5921-962e-99be7e3831fc'::uuid, 'Colombia'),
    ('2c28bc0d-f571-53f2-8b9c-66680df0551d'::uuid, 'Colombia'),
    ('3b226c83-93b2-567c-b660-fb202b7d4798'::uuid, 'Colombia'),
    ('a8c44118-ec73-55e2-84c6-f8eb08266254'::uuid, 'Colombia'),
    ('ae04d2cb-d9ad-517e-97ad-c9d62734c4d1'::uuid, 'Colombia'),
    ('ab52bc1b-a710-5d3c-aca4-f52c62a05af2'::uuid, 'Colombia'),
    ('cf8c02c9-6001-57cf-8f40-7909af4d0037'::uuid, 'Colombia'),
    ('75adcdff-d9bd-5a15-b478-bfce4a8ad439'::uuid, 'Croatia'),
    ('56d54261-d721-5a5d-b4cc-0c3636463b41'::uuid, 'Croatia'),
    ('2361a853-83e9-52a6-bc4c-f8b62e5e713a'::uuid, 'Cyprus'),
    ('51a4de86-2cbe-5440-b2d8-2df503431ef4'::uuid, 'Czech Republic'),
    ('78d3034a-60b5-5fb0-bfa5-742f9bc3c3e4'::uuid, 'Czech Republic'),
    ('e4bbac37-4978-52fa-8ed0-5c07a0599344'::uuid, 'Czech Republic'),
    ('af084cff-68da-5fe5-ad73-0c688bc5d579'::uuid, 'Denmark'),
    ('59a4128a-5b46-5d31-86ae-50311899103f'::uuid, 'Denmark'),
    ('4daf048a-c0f6-56b9-8d5c-e7efef945358'::uuid, 'Ecuador'),
    ('64ab2473-cea1-5ac9-91dc-c1461e41aa7c'::uuid, 'Ecuador'),
    ('cf61c6ab-9d63-5a5f-a879-f20e668d41cc'::uuid, 'Ecuador'),
    ('63a24113-435f-519c-a2e4-028d5b42ee25'::uuid, 'Ecuador'),
    ('f44e69a8-4745-50b5-b41a-170a17a0c52d'::uuid, 'Egypt'),
    ('8460444e-eeb5-59dd-afa5-aa93592843fd'::uuid, 'Egypt'),
    ('34f7140b-0cad-50a2-a9bc-b67ce2177c4f'::uuid, 'Egypt'),
    ('c85d5d27-2271-5277-9a0f-5320047b739c'::uuid, 'Egypt'),
    ('30b1fdce-e631-55e3-82ea-9c8711e128f6'::uuid, 'Egypt'),
    ('e4667a2a-22ce-55db-8c38-c165baf5e1e0'::uuid, 'Egypt'),
    ('a7adf1ca-17db-5cbf-93f1-6b21fb7d17bc'::uuid, 'Egypt'),
    ('6766204a-80fd-5854-a277-d22e211c7c42'::uuid, 'Egypt'),
    ('d3d13faf-f960-53a1-a1b6-ba598b947d61'::uuid, 'Egypt'),
    ('12f0ce07-031f-51fd-a1cc-988bafb7774e'::uuid, 'Egypt'),
    ('163ced7c-6186-5c93-848a-51528f576984'::uuid, 'Egypt'),
    ('fe38fe56-4a43-57ba-a6bb-5b8d4cbe2890'::uuid, 'Egypt'),
    ('c783d802-77fb-5e4a-a64a-57ece8150e52'::uuid, 'Egypt'),
    ('28d6d940-6ca4-50b8-a416-b6705fddf72e'::uuid, 'Egypt'),
    ('4e33384a-0ade-55f0-838b-58f9eecd847d'::uuid, 'Egypt'),
    ('75d803d5-36a0-569c-8d9c-13e3777158da'::uuid, 'Egypt'),
    ('e67596b2-10d3-5a39-b912-c6a4d0a1739c'::uuid, 'Egypt'),
    ('e2bec454-3778-5946-ae90-7b190d107a3d'::uuid, 'Egypt'),
    ('0ed67b00-96a5-5847-8894-1fcfd6406005'::uuid, 'England'),
    ('3e4ccf10-ce61-5763-9fad-d40121ab7cdc'::uuid, 'England'),
    ('dfa0e8b3-e435-54fb-af52-eb0072bb558b'::uuid, 'England'),
    ('00fa4506-6b71-55ba-83e1-200ceacbdff5'::uuid, 'England'),
    ('5646ff4d-a325-56cb-abe6-ee872887c323'::uuid, 'England'),
    ('2fffa5d4-79f1-5aa0-9de4-979332f8dc8b'::uuid, 'England'),
    ('e322e1ef-4cd7-522f-aaf1-5e50ac1246ff'::uuid, 'England'),
    ('9cc46e61-b534-5520-979a-e254d9d88004'::uuid, 'England'),
    ('c79329bf-ebf3-5757-83aa-48026c59b570'::uuid, 'France'),
    ('634d6709-1a99-52a8-857c-27736ecf31e2'::uuid, 'France'),
    ('616445fc-5e8b-5261-a15c-4d7c17ee64b0'::uuid, 'France'),
    ('79db21c7-9254-5f90-97b3-c0c0c0c11780'::uuid, 'France'),
    ('8797d79d-c8d3-5959-858b-ced76ab3b820'::uuid, 'France'),
    ('12153d92-ecf6-5b20-af28-740988585978'::uuid, 'France'),
    ('36b76f9d-0120-564a-9f50-afe0a631f0fc'::uuid, 'France'),
    ('2fdc31a0-19c6-5769-8d15-071721332097'::uuid, 'Germany'),
    ('51aa2ac0-dd90-5fa3-8995-dead274412f3'::uuid, 'Germany'),
    ('e7668b2f-5c29-5392-96b6-4881fe36adbe'::uuid, 'Germany'),
    ('8a4868a3-f2a2-503a-8e98-76fe7bcce9b2'::uuid, 'Germany'),
    ('2bf23a97-98d9-5f14-b08d-58702d67ead7'::uuid, 'Germany'),
    ('e6ca6fa2-7e69-5d03-814a-8c8c0e2abd4d'::uuid, 'Germany'),
    ('00b50ef3-3ffb-52e9-9402-bec29bd934f8'::uuid, 'Germany'),
    ('9f5cb0ee-df2b-5105-b4a1-a0c5fd680e6e'::uuid, 'Germany'),
    ('ddf5c13a-3a3e-584c-a629-c12611a5c100'::uuid, 'Germany'),
    ('6e25b5a4-b5da-5439-9475-cfc9c2c3b2e8'::uuid, 'Germany'),
    ('38650695-0473-5e3e-80f8-3cbbbbd60789'::uuid, 'Greece'),
    ('65e982e8-0c88-5d9d-ac40-201e6346342b'::uuid, 'Greece'),
    ('69ae417f-9996-51c1-8bca-2076c7a12657'::uuid, 'Hungary'),
    ('b4bf43d6-78d3-5cc8-b92f-ee35ecbff4a1'::uuid, 'Hungary'),
    ('a32bad1e-3dad-590e-b0f0-4720373722d0'::uuid, 'Hungary'),
    ('66475e2a-3f26-5077-8c5d-ceb36e08243e'::uuid, 'Hungary'),
    ('1139e990-5bfe-51e0-b9d9-75b9aa836296'::uuid, 'Hungary'),
    ('f2ecac40-f188-5139-bd5f-bfcf31e0c1b6'::uuid, 'Hungary'),
    ('950b8633-3e53-59df-8ff3-f7d461048158'::uuid, 'Hungary'),
    ('828b1e0a-d2dd-53d0-a85c-be165b4de6e1'::uuid, 'Hungary'),
    ('89004e9a-0201-5fee-9dc1-912993f02066'::uuid, 'Hungary'),
    ('5558290c-39c1-55f6-a8e8-b56f1d1f8cda'::uuid, 'Hungary'),
    ('d0778227-f652-56e1-b4ff-eab70311e677'::uuid, 'Hungary'),
    ('8e8eb6d1-8cf1-57e4-9a76-08e0ac16f338'::uuid, 'Hungary'),
    ('30343b32-f2c5-56e0-a63f-74db1c69099f'::uuid, 'Hungary'),
    ('fd46e2d0-c77d-5e96-8e4c-1206b931222d'::uuid, 'Hungary'),
    ('7dcf9ac7-0da0-586a-8297-9490cad9fbcc'::uuid, 'Hungary'),
    ('d288c57f-cb27-5b13-b355-15b3b7272bda'::uuid, 'Israel'),
    ('5429778d-6fab-5e60-8bf0-4f04c0802961'::uuid, 'Italy'),
    ('fc3a99a1-c617-54e3-8393-5f1d476a571e'::uuid, 'Italy'),
    ('5eb885dd-d452-5c59-85fb-6b02b139d2a9'::uuid, 'Italy'),
    ('9979ec0b-d493-51bd-9575-8f5e53aa7d58'::uuid, 'Italy'),
    ('501bb0bd-0568-5b58-873a-8ae08f8ae9db'::uuid, 'Italy'),
    ('4a3d69cd-fbf5-50fd-ba5b-102d2689189a'::uuid, 'Italy'),
    ('fd9446cf-9f58-5a0e-a64e-0f2fa685819f'::uuid, 'Italy'),
    ('fc80df35-a8aa-5c43-bd3f-659a062bec9b'::uuid, 'Italy'),
    ('609ea687-ffdf-58f4-98d6-9d72bae7d170'::uuid, 'Italy'),
    ('9d51ce6a-e2a0-5dd2-9105-3be1989cb1d9'::uuid, 'Kazakhstan'),
    ('346b5e90-6f7d-524b-87ce-2ec6c012d48d'::uuid, 'Morocco'),
    ('f1d0bf40-9579-5afc-a0db-7ce6a5ec137b'::uuid, 'Morocco'),
    ('2307d83c-88de-517e-9356-2ba4ae39989a'::uuid, 'Morocco'),
    ('acbdd3ec-9d33-5001-9c14-b4322b855a0a'::uuid, 'Morocco'),
    ('99a133d9-de2d-5b6c-b1aa-feb6dfac9ae4'::uuid, 'Morocco'),
    ('765eaaee-8e9a-51bd-9bdb-863d482b0a1e'::uuid, 'Morocco'),
    ('c187dfe6-186d-5045-b061-c31eadf65acc'::uuid, 'Morocco'),
    ('fb28ec27-d1b3-5e1d-9df9-18c691e90381'::uuid, 'Morocco'),
    ('eb4bf88e-d205-52ab-8c91-30a65e5d51f8'::uuid, 'Morocco'),
    ('42c66f4d-117a-5850-9787-9d01a399679f'::uuid, 'Morocco'),
    ('d1308741-719f-5b6f-8985-ef67250d4848'::uuid, 'Morocco'),
    ('98811c64-c3ab-5caa-b9bf-c4ec7aaddb54'::uuid, 'Morocco'),
    ('7b1e6186-3216-5782-bbb7-1f5bfaf62938'::uuid, 'Morocco'),
    ('d8ac95f8-7d2f-5454-b0c1-48bf37954134'::uuid, 'Morocco'),
    ('0c07d8a8-8f25-54bd-9861-c9a06f8f5cd7'::uuid, 'Morocco'),
    ('7efe1f17-f990-510b-aad5-a2ea631c2e18'::uuid, 'Morocco'),
    ('c05d6162-d4b6-5958-b1ae-a9a8df0c985e'::uuid, 'Netherlands'),
    ('d9972fd0-0314-5662-80cd-fce115df522f'::uuid, 'Netherlands'),
    ('0b4d856a-8266-5f47-9a1b-1d25838afc8b'::uuid, 'Netherlands'),
    ('a601bcc4-123c-5e24-aada-22eb1c14a471'::uuid, 'Netherlands'),
    ('6cdfc85d-32a2-5a6f-bb59-46d4dd554a5a'::uuid, 'Netherlands'),
    ('19926fb8-a3e7-510f-b163-af248a3f4163'::uuid, 'Paraguay'),
    ('0f8a37cb-1dcb-56cc-acd3-bd408263db28'::uuid, 'Paraguay'),
    ('1739fd8d-fb72-51d1-8d54-d71cf5ffc266'::uuid, 'Paraguay'),
    ('11a63fbf-e6c9-567d-9bd0-358ed1cfcac5'::uuid, 'Paraguay'),
    ('2d25d9e2-dc7b-5e37-9f02-e394c5030470'::uuid, 'Peru'),
    ('5ccd9051-f72c-5c79-bc30-84d3d59e3d44'::uuid, 'Peru'),
    ('7db5d3a4-48e8-5497-a901-d0f140915103'::uuid, 'Peru'),
    ('0eedb72e-14ec-5cba-8371-ab39383cbfa4'::uuid, 'Peru'),
    ('5f452601-cf38-552b-8ffd-51b27587a5c4'::uuid, 'Poland'),
    ('ea901f55-a2f6-53f3-9ca7-515f436e0408'::uuid, 'Portugal'),
    ('e80e2a09-bda1-5c28-8ba1-1616c5d4ae72'::uuid, 'Portugal'),
    ('90e96c1f-738a-5bdd-aea5-dba2dc2de6bd'::uuid, 'Portugal'),
    ('d897f609-0182-5d98-8455-bb050a6758e7'::uuid, 'Portugal'),
    ('bac1a3cf-877b-5ba8-9aab-8b69670dc780'::uuid, 'Portugal'),
    ('4863d326-ffa8-54ec-bf4a-819b97352d90'::uuid, 'Portugal'),
    ('afca69f1-1623-57da-9b0d-ba4e6ef55f1a'::uuid, 'Romania'),
    ('871a2921-de78-5089-8d9f-9c755d546f01'::uuid, 'Romania'),
    ('e0a0ce86-7db9-5c61-bc62-c6d8b99c2dec'::uuid, 'Romania'),
    ('5969ec21-6396-5416-bce1-0b55fb17daac'::uuid, 'Russia'),
    ('f89d80e0-340f-5baa-9ede-22b226e10e8e'::uuid, 'Russia'),
    ('b5dd9e0e-6d91-5d32-9b73-e049932e0ca9'::uuid, 'Russia'),
    ('fb47f648-2e60-5473-94a0-882c156ea8da'::uuid, 'Russia'),
    ('d7170fbd-7ca4-572a-b6f6-b486dd0c568f'::uuid, 'Russia'),
    ('5b2de215-0535-528e-8e9b-5d4de5adf466'::uuid, 'Scotland'),
    ('4dcd62b3-e174-5ea0-add6-5d6cf6202a6e'::uuid, 'Scotland'),
    ('08d8b042-e740-5d24-b06d-bc83aad6d8d3'::uuid, 'Scotland'),
    ('38dbf69f-513c-5b4f-99b3-c5b8d56acf43'::uuid, 'Scotland'),
    ('ef113d64-ce47-5ce6-aa6b-8eea1d754916'::uuid, 'Scotland'),
    ('1dc83978-1241-53a0-a771-16e546f6a567'::uuid, 'Scotland'),
    ('2b566a39-ec5d-538b-ae2d-b565fcc5dd3b'::uuid, 'Scotland'),
    ('50f4c343-046b-5481-8318-ab736cc3b094'::uuid, 'Scotland'),
    ('e543ae09-78ce-5827-b5d1-c6840a8a88f7'::uuid, 'Scotland'),
    ('cfc3fefd-7b51-5533-82b1-1fa8992830c0'::uuid, 'Scotland'),
    ('dfac365d-03e2-51f1-9aad-799b56c69fc3'::uuid, 'Scotland'),
    ('13cd2a72-6d1d-5ce9-838c-3c1f32206b49'::uuid, 'Scotland'),
    ('5cb8bc44-705e-58e2-8e9d-b1ddb8201a2c'::uuid, 'Scotland'),
    ('16c3ac53-0171-5e62-b2d7-70758698eff7'::uuid, 'Scotland'),
    ('9ddd3806-9033-5ccc-8c2c-e5d02e8bafaa'::uuid, 'Scotland'),
    ('7b47eae4-2404-510e-89b6-44bfc65e12dc'::uuid, 'Scotland'),
    ('be08b654-fd29-57c8-bc85-de9470ddbfcf'::uuid, 'Scotland'),
    ('7fd73d77-82d6-5416-a030-4f452a057b10'::uuid, 'Scotland'),
    ('3cf98ddc-bab5-5c3d-b7b9-61cb30a21074'::uuid, 'Scotland'),
    ('20193503-8d8b-5a21-bc05-a2dfca78627c'::uuid, 'Scotland'),
    ('7a2579f6-aef9-573e-8693-ded028bb422e'::uuid, 'Scotland'),
    ('f2c099cf-2e1e-5548-93bf-d95a2496e5c2'::uuid, 'Scotland'),
    ('d3bb2f86-9d6a-5850-b4c4-d550015716c6'::uuid, 'Scotland'),
    ('8f3ad23b-8033-53e0-8077-c6131360bba0'::uuid, 'Scotland'),
    ('bf3c185b-9bee-510b-9e86-5f49bc5808c5'::uuid, 'Scotland'),
    ('b71255ec-d72c-5eba-b7de-31b9f3aaeccc'::uuid, 'Scotland'),
    ('27e06111-4681-5f39-aaec-34333ce2508b'::uuid, 'Scotland'),
    ('f814b078-0308-5996-8819-8428d988123c'::uuid, 'Scotland'),
    ('fb646e41-d479-5a06-9ec4-58379f07dba0'::uuid, 'Scotland'),
    ('df5014b6-1362-57fe-891e-c66b3fa702e3'::uuid, 'Scotland'),
    ('fba5be4d-a1d8-5704-b30e-c12d9b3d22f1'::uuid, 'Scotland'),
    ('9929afdf-3391-53b1-b6bd-729f6bdd3b87'::uuid, 'Scotland'),
    ('28eeee93-2556-59bb-ae6d-92e2f969a815'::uuid, 'Scotland'),
    ('1ab37fda-7f51-5a3d-ba80-31ca40695113'::uuid, 'Scotland'),
    ('9f8b6db1-d3b3-5db9-97be-2150506af8ba'::uuid, 'Scotland'),
    ('283f88d4-462a-56d8-a91e-2c37672e39a2'::uuid, 'Scotland'),
    ('f43e0dbd-0d1c-527e-894c-1bb4240ef8a8'::uuid, 'Scotland'),
    ('29c98c66-6d9c-5c10-a971-2dbbeb8abc7c'::uuid, 'Scotland'),
    ('b04f9521-625f-5127-bf31-c3c04e51a30a'::uuid, 'Scotland'),
    ('5b428309-48ee-5e99-85ca-0de329242bc6'::uuid, 'Scotland'),
    ('3788030d-951e-5f58-87b3-8bdb73328490'::uuid, 'Scotland'),
    ('fa3d7785-8ca3-5b73-8318-927dd1d044c3'::uuid, 'Serbia'),
    ('f11f8fc7-0925-5f34-a542-f81bf14962f5'::uuid, 'Serbia'),
    ('02bdba4c-b53c-50b8-a869-57b44b6b1bed'::uuid, 'Slovakia'),
    ('85c9279b-825b-5de6-8446-ab483dbb3bf6'::uuid, 'Slovenia'),
    ('0f838342-4c21-5cfe-8676-4bb63558feb9'::uuid, 'Spain'),
    ('96c14026-1224-5543-9bc4-535244b83a1b'::uuid, 'Spain'),
    ('5a936c7d-b4ca-56bf-9702-a9e2cb2f0f39'::uuid, 'Spain'),
    ('0dc9c70c-c10c-5196-a1a7-66594dc2ab59'::uuid, 'Spain'),
    ('452cf622-a5c8-5d55-922b-0b5591e52a91'::uuid, 'Spain'),
    ('7faff98e-6778-5f3f-bd57-9cd6b98dcf4d'::uuid, 'Spain'),
    ('d9c6fe9e-8610-56cc-bf6d-343aaf428e81'::uuid, 'Spain'),
    ('8cfbfc15-c04d-5ffa-8817-e2d56d09d201'::uuid, 'Spain'),
    ('aa3e1c98-9b3e-5573-8a4e-b432bb8ad6a8'::uuid, 'Spain'),
    ('9e8d33e5-bff9-51b4-b06a-bbe57d639bfc'::uuid, 'Spain'),
    ('85a47d98-ec4f-539c-8483-54809a2bec59'::uuid, 'Spain'),
    ('1c78e5ab-0f7e-5058-9c4c-22618698d0c6'::uuid, 'Sweden'),
    ('e47023e2-6d78-5681-9da1-dfc21fccfe5f'::uuid, 'Switzerland'),
    ('122277b7-b2ba-5540-b2e5-f7cfa1582328'::uuid, 'Switzerland'),
    ('715e9031-7c70-55ca-8065-6a88dd0a3a35'::uuid, 'Turkey'),
    ('ecadc8e7-a426-597d-aeda-f5b8614b63e9'::uuid, 'Turkey'),
    ('af3aaf31-2236-56ed-8858-0f7bf54ad2d1'::uuid, 'Turkey'),
    ('b6e61dd6-f6aa-511d-b8d6-fa52a5ed237a'::uuid, 'USA'),
    ('26b38449-2b77-5ade-b30d-f0a5b49c7cca'::uuid, 'USA'),
    ('46bf93ec-cdc2-5b44-a702-a15bdc442b7d'::uuid, 'USA'),
    ('f02601d7-96b2-5eeb-892f-42948f4f3bc0'::uuid, 'USA'),
    ('5d9d3e22-de5d-51d8-904d-ec407379b564'::uuid, 'USA'),
    ('c7c8fe84-c2a5-5e18-8d85-69a68e11a295'::uuid, 'USA'),
    ('05fcf4f0-a7fb-54cb-bf03-34956e530e93'::uuid, 'USA'),
    ('b39a84ba-20ce-5172-984f-eb846ce07a59'::uuid, 'USA'),
    ('832df2d0-125d-5861-b04f-b0e713a45e2e'::uuid, 'USA'),
    ('15da5b20-8563-5792-997c-dfae137a027c'::uuid, 'USA'),
    ('16cfb421-c2d0-5070-bb54-02e0a15c370b'::uuid, 'USA'),
    ('26d253ae-7b44-56fd-b5f9-01f743dbf8f8'::uuid, 'USA'),
    ('2860d2c4-23ac-5ba8-9eb1-90a67153ea41'::uuid, 'USA'),
    ('d8404e8e-ce9c-51c1-a54f-db5da3c200a3'::uuid, 'USA'),
    ('e9a77e3f-918d-5e61-a238-abfcd32fe9b9'::uuid, 'USA'),
    ('43a7d06d-094c-5920-90fe-89deddbb12e2'::uuid, 'USA'),
    ('ec0a11bd-f4bc-55e3-960c-14e2db499e7a'::uuid, 'USA'),
    ('205f5f7f-4ea3-5f1d-b9dc-ce392d18305e'::uuid, 'USA'),
    ('4359ca15-f159-5fbd-a405-e2a6c5759744'::uuid, 'USA'),
    ('6f7a1611-d341-5e32-8dd5-f5779ae0471e'::uuid, 'USA'),
    ('3d0d399e-b81d-5a3d-a294-28ca6646b355'::uuid, 'USA'),
    ('69675219-f9cf-57dc-9c34-8a8bdcc61c86'::uuid, 'USA'),
    ('3f995ceb-b8df-5bce-9513-328c06adda77'::uuid, 'USA'),
    ('8fcbb9a0-536a-5fd6-b62b-7932c3bd7869'::uuid, 'USA'),
    ('68fe9f50-9b88-5adc-8a34-322e1676049f'::uuid, 'USA'),
    ('664fb368-a355-54bc-aab3-287f3b13fcd0'::uuid, 'USA'),
    ('cb051cae-cb6a-5e12-a8d4-f5b683b9f3bd'::uuid, 'USA'),
    ('b0729c30-3fd9-564a-b092-0bd6fc8ceee4'::uuid, 'Ukraine'),
    ('1d148dcd-ab25-588c-86bf-3f312acc7d5a'::uuid, 'Ukraine'),
    ('6362ca34-f47d-5d5c-a295-e9dcc7150a36'::uuid, 'Ukraine'),
    ('1c31363f-d4bb-5f68-b89d-d758a3cf55d6'::uuid, 'Uruguay'),
    ('7c8ca99c-a44a-5ed8-ba8e-d875db23af6b'::uuid, 'Uruguay'),
    ('b8792fd3-7e49-56f4-bbcd-bd30b33a2e9e'::uuid, 'Uruguay'),
    ('59f8c029-e9d3-5035-9e78-8ed975a1230f'::uuid, 'Uruguay'),
    ('da2b61fc-9b1c-579c-9d0e-f05f1618a56e'::uuid, 'Venezuela'),
    ('5a847d80-62a1-5303-8966-79beb86f75f3'::uuid, 'Venezuela'),
    ('1c106e83-e1dd-5121-a33a-be0836842004'::uuid, 'Venezuela'),
    ('45224536-1bc4-5284-8f99-0bad95ffdf93'::uuid, 'Venezuela')
) v(team_id, country)
WHERE t.team_id = v.team_id AND t.country = v.country AND t.origin_country = 'World';
