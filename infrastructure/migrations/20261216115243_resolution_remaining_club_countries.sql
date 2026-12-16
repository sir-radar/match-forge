-- matchforge-release: {"effect": "DATA_MUTATION", "previous_build_compatible": true, "reason": "Populates missing country on remaining single-domestic-country product_teams (with cross-border club overrides) while preserving origin_country unchanged. No team IDs, mappings, admissions, fixtures, merges, or settlements change."}
-- +goose Up

-- Preserve origin_country before updating displayed country so ORIGIN_ANCHOR derivation never changes.
UPDATE football.product_teams t
SET origin_country = coalesce(t.origin_country, t.country),
    country = v.country,
    updated_at = statement_timestamp()
FROM (VALUES
    ('d1f04d8a-dd85-53f7-86c1-24b7de07eae3'::uuid, 'Albania'),  -- Egnatia
    ('6a4d2162-13d2-589a-bd44-265ca94eff63'::uuid, 'Albania'),  -- Elbasani
    ('995172d4-a0c3-51b5-8069-595a9b2ff1e0'::uuid, 'Albania'),  -- FC Dinamo City
    ('f21fa21b-1fb6-5e40-b376-dbba5e1a99ca'::uuid, 'Albania'),  -- KF Tirana
    ('0e5f94fa-7ff4-5b97-b797-cb01a2cb7157'::uuid, 'Albania'),  -- Laçi
    ('0851922c-576c-5f8a-9ca1-8d4a36c02d13'::uuid, 'Albania'),  -- Partizani
    ('1151e511-1c2c-5d7f-95f4-837b408f6464'::uuid, 'Albania'),  -- Skënderbeu
    ('8fb35107-3443-56a9-9dc7-c9bd88469e6d'::uuid, 'Albania'),  -- Teuta Durrës
    ('32e48bdd-f8a5-58e3-bb66-3177768f6f8f'::uuid, 'Albania'),  -- Vllaznia
    ('e1f7511d-2962-5f5c-9b8a-d05a924be820'::uuid, 'Albania'),  -- Vora
    ('9b67b8c5-c9f0-5d46-a27d-c4c0bc1b451d'::uuid, 'Algeria'),  -- CR Bélouizdad
    ('c8ff39bb-5ca3-59fc-8778-bedd52e2d80a'::uuid, 'Algeria'),  -- CS Constantine
    ('de18ec8a-0958-5905-879e-734eb652c01a'::uuid, 'Algeria'),  -- ES Mostaganem
    ('10de35b4-eb69-5479-a9f8-70a41d479448'::uuid, 'Algeria'),  -- ES Sétif
    ('23d69739-1a0b-5724-a708-fbc9bd186da6'::uuid, 'Algeria'),  -- JS El Biar
    ('a6b57571-7fff-577c-8273-5d0bfeb48d82'::uuid, 'Algeria'),  -- JS Saoura
    ('af5d3f8b-5fc4-523a-9bf8-44bd57055e1f'::uuid, 'Algeria'),  -- MC Alger
    ('c486e8d2-6eb3-5d54-8f97-96440d5dcf1f'::uuid, 'Algeria'),  -- MC El Bayadh
    ('73b13dbe-08f0-504d-be10-f397c63c5f75'::uuid, 'Algeria'),  -- MC Oran
    ('1fba4435-1b9b-5cb0-a144-b1588005857f'::uuid, 'Algeria'),  -- NC Magra
    ('96890090-ac02-50b0-af29-ea4f8f0f4f0e'::uuid, 'Algeria'),  -- Paradou AC
    ('751ff3c8-ba69-5a51-a5ef-51885cab47dc'::uuid, 'Algeria'),  -- US Biskra
    ('8767dd0f-0619-5aa1-b304-a1b6d7cda740'::uuid, 'Algeria'),  -- USM Alger
    ('bcedd1cf-8e1f-5540-af72-386206b8fdba'::uuid, 'Algeria'),  -- USM Khenchela
    ('a4c02223-7a4f-5e84-83f0-980e7d952f62'::uuid, 'Andorra'),  -- FC Rangers
    ('6620a768-2c35-5a78-87b7-86377993ea61'::uuid, 'Argentina'),  -- Aldosivi
    ('69840128-1a2f-5ec1-a61c-6fc547ffa0d3'::uuid, 'Argentina'),  -- Aldosivi
    ('54e8f741-f96b-5eb2-bdcb-a4cc93d94486'::uuid, 'Argentina'),  -- All Boys
    ('e8d425e9-4bbf-5b41-b9f4-f522c7cf59c4'::uuid, 'Argentina'),  -- Almirante Brown
    ('7da7df01-1448-558b-a559-b3798bc0cd02'::uuid, 'Argentina'),  -- Argentino de Quilmes
    ('96d53dac-de5d-51da-85ff-b734686366c2'::uuid, 'Argentina'),  -- Argentino Monte Maíz
    ('83029988-2084-5722-8677-38c8ba6f3081'::uuid, 'Argentina'),  -- Argentinos Juniors
    ('23fe4587-c0f9-5026-bbe3-a2b9a4f97804'::uuid, 'Argentina'),  -- Atlanta
    ('ddf3d879-196f-5f30-a4ca-4defca1d5377'::uuid, 'Argentina'),  -- Atlético Güemes
    ('3d8cd453-7a51-593b-aec6-a71af9236caf'::uuid, 'Argentina'),  -- Atlético Tucumán
    ('b4847d05-e53c-55e7-a466-9bc989b46df4'::uuid, 'Argentina'),  -- Atlético Tucumán
    ('8f82741e-2c72-5bb3-8bee-d2758cab6ef9'::uuid, 'Argentina'),  -- Banfield
    ('917087a1-82ed-5cfe-9c45-e4cf4cb8abb7'::uuid, 'Argentina'),  -- Banfield
    ('1f161e3b-df21-5916-a32c-9bf7c578f2b5'::uuid, 'Argentina'),  -- Barracas Central
    ('374fc6c9-0428-5d40-b548-340cc28028cb'::uuid, 'Argentina'),  -- Barracas Central
    ('3be7ea41-4327-5f3e-8307-f6cb5e2186e4'::uuid, 'Argentina'),  -- Belgrano
    ('f316458d-b91d-5d51-b16b-4116c2762eb6'::uuid, 'Argentina'),  -- Belgrano
    ('04985088-3eac-5f82-ad57-932e11eec6df'::uuid, 'Argentina'),  -- Boca Juniors
    ('79ab183b-c4e7-5db4-9c70-7211f7db4f65'::uuid, 'Argentina'),  -- Boca Juniors
    ('9e583e06-dda4-5a81-959c-c328c5e5fc6c'::uuid, 'Argentina'),  -- Boca Unidos
    ('1e426a49-83fd-5ad8-9e82-83cd39be9f30'::uuid, 'Argentina'),  -- CA Alvarado
    ('5db592cb-e343-506e-a20f-c2c8f5843589'::uuid, 'Argentina'),  -- CA Defensores Unidos
    ('cd38ed6c-dec8-5c33-8b0a-ffa6bd3a5bc7'::uuid, 'Argentina'),  -- CA Ferrocarril Midland
    ('b74e4c1d-9abe-57d9-9e5b-bfa7e155b40d'::uuid, 'Argentina'),  -- CA Talleres Remedios de Escalada
    ('ade47a13-b8b1-5aa5-9304-7d79a6ec6a27'::uuid, 'Argentina'),  -- Central Córdoba de Santiago
    ('0755e235-6a86-5f0c-b913-023fcd7baa73'::uuid, 'Argentina'),  -- Club Atlético Estudiantes
    ('2dc234b1-b2d1-52dc-9fdf-ee3231807aa7'::uuid, 'Argentina'),  -- Club Atlético Platense
    ('9eca510f-323a-5f14-84e0-a0766800008f'::uuid, 'Argentina'),  -- Club Atlético Platense
    ('e857d353-ac31-5340-b2a8-cff0907fc6bc'::uuid, 'Argentina'),  -- Club Cipolletti
    ('9fd50958-5138-56e5-a4a3-f8e4c57a1ba2'::uuid, 'Argentina'),  -- Colón
    ('8d7d331c-15ab-5262-a247-3321e11c39af'::uuid, 'Argentina'),  -- Defensa y Justicia
    ('c1e64ce5-8da0-54d8-8373-5dc329a550ad'::uuid, 'Argentina'),  -- Defensa y Justicia
    ('44b9e950-bb56-5704-92e9-1c33eab2e140'::uuid, 'Argentina'),  -- Deportivo Madryn
    ('9bc2a235-e665-5b03-bf07-ca54f0254d60'::uuid, 'Argentina'),  -- Deportivo Maipú
    ('240ac222-518a-5634-ae11-a006054e0805'::uuid, 'Argentina'),  -- Deportivo Morón
    ('0d047453-80c6-57e8-8206-6ff48ff480d2'::uuid, 'Argentina'),  -- Deportivo Riestra
    ('adc84ce4-5094-5e05-bff4-e83e3a1f4219'::uuid, 'Argentina'),  -- Deportivo Riestra
    ('b541525c-c08f-528d-9b9d-b86ca7ff76c4'::uuid, 'Argentina'),  -- Douglas Haig
    ('09ac9112-4c94-5892-88f3-9e2d56a45209'::uuid, 'Argentina'),  -- Estudiantes
    ('bebf6162-29c5-556b-991f-c059e8bd7ecb'::uuid, 'Argentina'),  -- Estudiantes
    ('469b6b51-58e3-567a-92bf-63ed307a9752'::uuid, 'Argentina'),  -- Estudiantes de Río Cuarto
    ('832f6d72-3a40-52c7-8fb0-742d4280cab3'::uuid, 'Argentina'),  -- Estudiantes de Río Cuarto
    ('38c3b9da-db68-5b3d-abfa-aea3d9fd414d'::uuid, 'Argentina'),  -- Flandria
    ('8a3ed7d2-ab3a-541b-a591-eafae45ea11b'::uuid, 'Argentina'),  -- Gimnasia LP
    ('ef97a185-ee0e-5fb2-9e35-417529e1e601'::uuid, 'Argentina'),  -- Gimnasia LP
    ('74e84206-63fe-54c6-8b6e-044b4f760046'::uuid, 'Argentina'),  -- Gimnasia Mendoza
    ('d65257a7-aa41-5e7d-855d-7128aaacf580'::uuid, 'Argentina'),  -- Gimnasia Mendoza
    ('212cf099-80e1-541c-b169-6c39ed08f898'::uuid, 'Argentina'),  -- Gimnasia y Esgrima de Chivilcoy
    ('5a10e8fd-300a-59d4-95c0-851d62082f4d'::uuid, 'Argentina'),  -- Gimnasia y Esgrima de Concepcion
    ('88279e26-78e0-5cb4-90d7-e80a562d919d'::uuid, 'Argentina'),  -- Godoy Cruz
    ('2ed85b99-c129-5bbc-9d19-1226846e34f7'::uuid, 'Argentina'),  -- Huracán
    ('fc1d640a-6430-5e4d-9bb8-ad0750c20466'::uuid, 'Argentina'),  -- Huracán
    ('8b75e63f-e003-5c41-a46d-15dcf81cbe93'::uuid, 'Argentina'),  -- Independiente
    ('b979c2e0-81f9-5963-8e81-715386feab13'::uuid, 'Argentina'),  -- Independiente
    ('2e514f9e-7849-5fda-bba1-bff6407c525c'::uuid, 'Argentina'),  -- Independiente Rivadavia
    ('d0b633d6-d795-5860-9aa2-80a9d0830c2c'::uuid, 'Argentina'),  -- Independiente Rivadavia
    ('6c4f1bed-af70-5892-a2b4-a38448ac3f8d'::uuid, 'Argentina'),  -- Instituto
    ('d267adef-f2e7-5c84-ac80-c4c8da8f8786'::uuid, 'Argentina'),  -- Instituto
    ('cef0a091-4a42-5a46-a1b3-1d27f2d64d53'::uuid, 'Argentina'),  -- Juventud Antoniana
    ('bc3d0179-c551-5706-9b77-296af5f3282d'::uuid, 'Argentina'),  -- Kimberley
    ('13b4c887-0998-528d-9e90-75fbc183db5d'::uuid, 'Argentina'),  -- Lanús
    ('44c0e5eb-240b-508b-b907-67734547279e'::uuid, 'Argentina'),  -- Lanús
    ('fa1dbc45-77cd-5fd7-8bbb-774a35bcafbf'::uuid, 'Argentina'),  -- Los Andes
    ('0f345343-37e8-56f0-a4e3-3159c16e95e4'::uuid, 'Argentina'),  -- Newell's Old Boys
    ('67a83bc7-e044-501d-ab4c-9fdfa0ce4fe1'::uuid, 'Argentina'),  -- Newell's Old Boys
    ('71a9f862-a65c-560f-ac10-fd44f6800060'::uuid, 'Argentina'),  -- Racing Club
    ('7dc6cbc1-c4a3-5783-9bf4-278861fb75f8'::uuid, 'Argentina'),  -- Racing Club
    ('711fe70d-6d89-5d15-b41b-7bd472604845'::uuid, 'Argentina'),  -- River Plate
    ('a3ff6312-5db2-5b98-872a-9cf156b82d52'::uuid, 'Argentina'),  -- River Plate
    ('3b6e1cab-a92e-5e17-897d-02e541a7682a'::uuid, 'Argentina'),  -- Rosario Central
    ('7faf4572-dccf-52c9-9b43-1dfc13bc1098'::uuid, 'Argentina'),  -- Rosario Central
    ('44f03f24-4b32-5a41-a7cc-b8ba03e22788'::uuid, 'Argentina'),  -- San Lorenzo
    ('74bdd464-7a38-5ca8-b91c-dcbf0502143c'::uuid, 'Argentina'),  -- San Lorenzo
    ('a7550563-35ff-543c-9ef2-bb28f5f2650a'::uuid, 'Argentina'),  -- San Martín de Tucumán
    ('6cdec7e4-66c3-5081-973b-889b436e0b81'::uuid, 'Argentina'),  -- San Martín San Juan
    ('aa909541-ce9f-58f6-abc2-4f74027d2f50'::uuid, 'Argentina'),  -- Sarmiento
    ('ece9b992-2715-5dca-8c44-5df673e02bb7'::uuid, 'Argentina'),  -- Sarmiento
    ('f8786c62-7975-503d-a607-7636341523c1'::uuid, 'Argentina'),  -- Sarmiento de La Banda
    ('b48a69dc-423e-5bb9-ae12-39966af2f7bb'::uuid, 'Argentina'),  -- Sol de America Formosa
    ('2607329e-525d-5674-ac89-4b7a7998e788'::uuid, 'Argentina'),  -- Talleres
    ('8a1e4f42-da9d-5c58-abcd-dce87d71b1a7'::uuid, 'Argentina'),  -- Talleres
    ('6f680526-1d0b-5d96-84de-f84ccfe5c5f1'::uuid, 'Argentina'),  -- Tigre
    ('ab6e28e6-9d4c-5863-a7b0-8fa5393ce2e8'::uuid, 'Argentina'),  -- Tigre
    ('70854536-1cde-530f-ad17-81cd827e57e4'::uuid, 'Argentina'),  -- Unión
    ('e6c8e622-bc7c-586f-bbe2-7bc564198f84'::uuid, 'Argentina'),  -- Unión
    ('ac343ac6-e473-5fe2-b0ba-cf01eb0456d0'::uuid, 'Argentina'),  -- Vélez Sarsfield
    ('ac3f1386-087e-5453-89e6-f4587a952588'::uuid, 'Argentina'),  -- Vélez Sarsfield
    ('25753df9-4604-50f6-bf83-33838314c1b9'::uuid, 'Armenia'),  -- BKMA
    ('0874592a-926f-5546-b416-2a72d3ade577'::uuid, 'Armenia'),  -- Pyunik
    ('3c34b89f-817d-5a0b-b3b4-b640c846163b'::uuid, 'Armenia'),  -- Shirak
    ('52c2c249-1dd8-585c-9872-ba558b16d03f'::uuid, 'Armenia'),  -- Syunik
    ('d1ae2582-a512-5d57-b56f-bdba6ac052f5'::uuid, 'Armenia'),  -- West Armenia
    ('ae2cbccd-bbf7-59d0-9ebf-1ff8d35dfd1c'::uuid, 'Australia'),  -- Adelaide City
    ('75e5f14e-28b8-590c-9f7a-8d62cf0f5186'::uuid, 'Australia'),  -- Adelaide United
    ('8a78cdd7-38aa-518c-9370-8ea4593aa504'::uuid, 'Australia'),  -- Adelaide United
    ('970feb21-3622-5b12-a461-59948594c9c3'::uuid, 'Australia'),  -- APIA Leichhardt FC
    ('27ccdd4e-d724-5322-aab3-84cb8a83274f'::uuid, 'Australia'),  -- Armadale
    ('907d16d9-743a-5f1a-83f8-e88d4f25b7cb'::uuid, 'New Zealand'),  -- Auckland FC
    ('ea3bc7d0-d49b-5ede-b330-6d839fdf68c5'::uuid, 'New Zealand'),  -- Auckland FC
    ('0fe6255e-cf2e-589a-a7c4-fd8a6ed74004'::uuid, 'Australia'),  -- Avondale FC
    ('9b7cda17-19ec-53f3-a2ac-24c0066d4a35'::uuid, 'Australia'),  -- Bayswater City
    ('a7e93941-3611-52c0-9081-63bb979bbade'::uuid, 'Australia'),  -- Bentleigh Greens
    ('d50004d7-8bbd-578e-bad5-e8e60af39647'::uuid, 'Australia'),  -- Bonnyrigg White Eagles
    ('792f3199-4940-5bdc-9c7b-8850f4b6a9fa'::uuid, 'Australia'),  -- Brisbane City
    ('72333dba-ae66-5ae6-a989-7aaea2ebf3e4'::uuid, 'Australia'),  -- Brisbane Roar FC
    ('d80f9434-665d-5f5e-bf64-84e8927fb7ff'::uuid, 'Australia'),  -- Brisbane Roar FC
    ('3ed607fc-b13b-521c-be23-7dae0e95cf65'::uuid, 'Australia'),  -- Broadmeadow Magic
    ('5537aa32-750c-5ba5-92af-02415e6d773f'::uuid, 'Australia'),  -- Campbelltown City
    ('ccce3aad-8c06-5b34-85be-b8a409f34e0c'::uuid, 'Australia'),  -- Canberra Croatia
    ('855a153e-e1cc-5fb6-8f54-bfecfb6f6973'::uuid, 'Australia'),  -- Central Coast Mariners
    ('a5bd88a1-e60c-5a26-9415-065492ad1dd9'::uuid, 'Australia'),  -- Central Coast Mariners
    ('dedeebd8-9c53-5275-8a71-8871cad9b36b'::uuid, 'Australia'),  -- Central Coast Mariners
    ('c1001081-00a3-5210-8aaa-237f6e769388'::uuid, 'Australia'),  -- Cockburn City
    ('e512c1ff-ba99-5527-947e-6ae2553d3bfe'::uuid, 'Australia'),  -- Devonport City
    ('6eac7a5a-c6c8-5475-9b3a-3f6ee560e8bf'::uuid, 'Australia'),  -- Edgeworth Eagles
    ('655fa907-618c-50b8-82d6-e070c2e92bfd'::uuid, 'Australia'),  -- Floreat Athena
    ('5b7b338e-57fc-5405-9619-6f900d993c23'::uuid, 'Australia'),  -- Gold Coast Knights
    ('b33f6c07-539d-551f-b82a-ce40d2720b50'::uuid, 'Australia'),  -- Goulburn Valley Suns
    ('8e4582a4-6a9f-5752-bd3a-e9256159d470'::uuid, 'Australia'),  -- Green Gully Cavaliers
    ('c8acbaa9-bef6-5d71-9207-22622d7e2050'::uuid, 'Australia'),  -- Heidelberg United
    ('ba645e58-5fbb-5c3f-bedd-d702bd2006b3'::uuid, 'Australia'),  -- Hellenic
    ('5476264e-3a6c-5587-b430-6f4ddcc58c42'::uuid, 'Australia'),  -- Inglewood United
    ('36bfff54-a942-513a-ad86-fdeaefe1ef90'::uuid, 'Australia'),  -- Inter Lions FC
    ('7565f3ff-9753-54aa-a594-6d031250e7b8'::uuid, 'Australia'),  -- Lions FC
    ('4eff2dbb-44b9-503d-a916-00cf7ea99f6c'::uuid, 'Australia'),  -- Logan Lightning
    ('b28fd31d-3862-5718-8dac-f9b229f91eaa'::uuid, 'Australia'),  -- Macarthur FC
    ('ebec5df0-b4ce-5d1c-b436-e651ff80ecc1'::uuid, 'Australia'),  -- Macarthur FC
    ('dd41cc17-c4e4-5394-a05a-7b92eb80f311'::uuid, 'Australia'),  -- Magpies Crusaders
    ('b04686c3-01b4-59ef-9874-56a9e3488451'::uuid, 'Australia'),  -- Marconi Stallions
    ('95eaf975-fb25-5887-b9c2-6b625fb5dbfd'::uuid, 'Australia'),  -- Melbourne City FC
    ('b5ac5817-6813-5531-bf5d-e6734817a9a8'::uuid, 'Australia'),  -- Melbourne City FC
    ('f1dbf052-bd0e-5eeb-b96e-79c4a489edf7'::uuid, 'Australia'),  -- Melbourne City FC
    ('702ad050-3cdd-5761-af7a-1300dbdb6e27'::uuid, 'Australia'),  -- Melbourne Knights
    ('22cee302-553b-569a-870c-2bb9b1bf199d'::uuid, 'Australia'),  -- Melbourne Victory
    ('39caed2c-2300-59dd-9a85-28d6d3cd6d37'::uuid, 'Australia'),  -- Melbourne Victory
    ('757be43c-4144-5f63-aa6f-72c51c5b7990'::uuid, 'Australia'),  -- Mindil Aces
    ('23b5aaa7-22fd-5cf8-9950-364706677631'::uuid, 'Australia'),  -- Modbury Jets
    ('0d03b57e-2696-5c7c-bca4-aad0049a89d0'::uuid, 'Australia'),  -- Monaro Panthers
    ('9137e698-c937-5ac8-bdd5-70e89513eed8'::uuid, 'Australia'),  -- Moreton City Excelsior
    ('2bb7d312-ea6e-52f5-9d3a-50d0c4219685'::uuid, 'Australia'),  -- Newcastle Jets
    ('a5db7b92-cc5c-59c5-b922-4394a3ba5ebd'::uuid, 'Australia'),  -- Newcastle Jets
    ('f14aae2c-3173-528c-ab28-935c1bf7096d'::uuid, 'Australia'),  -- Newcastle Jets
    ('b1f383f2-6bb7-5909-8595-bf5fc54ec357'::uuid, 'Australia'),  -- Newcastle Olympic
    ('90d34678-bd16-517d-94aa-8a223a5649ea'::uuid, 'Australia'),  -- Northcote City
    ('8a6cc7a8-a4e3-56c2-b9b6-ed76eca974c2'::uuid, 'Australia'),  -- North Eastern Metro Stars
    ('bc4770e5-da4e-52a8-b356-60a8a591758d'::uuid, 'Australia'),  -- Oakleigh Cannons
    ('48a706c0-79d1-5cfa-92ee-7c5e08a5a366'::uuid, 'Australia'),  -- Peninsula Power
    ('58cab215-5574-5eb1-99ec-160385a00a98'::uuid, 'Australia'),  -- Perth Glory
    ('76d83497-dad1-59c9-a55c-e06a1dc2786b'::uuid, 'Australia'),  -- Perth Glory
    ('8ddf792b-95b5-5436-812c-c473e9bce51c'::uuid, 'Australia'),  -- Perth Glory
    ('166d3916-7899-57b8-bc0c-a507343454f4'::uuid, 'Australia'),  -- Preston Lions
    ('64369056-fe4f-58ea-97a5-10be397723c3'::uuid, 'Australia'),  -- South Hobart
    ('788a9bfb-7565-515b-9e0a-2b89e3b863e7'::uuid, 'Australia'),  -- Spirit FC
    ('fc8c6f85-4a1d-53f6-95f7-05d7dc72a6df'::uuid, 'Australia'),  -- Sutherland Sharks
    ('2b15daaa-097c-50f5-b1c0-0a32d3fe7b77'::uuid, 'Australia'),  -- Sydney FC
    ('33d769be-9c3b-5b00-9b65-fe1cdc19fb86'::uuid, 'Australia'),  -- Sydney FC
    ('b7c2a662-598e-5f9f-bff0-dca283c19c94'::uuid, 'Australia'),  -- Sydney FC
    ('302d4b97-9769-5677-8a96-12415e729a2d'::uuid, 'Australia'),  -- Sydney Olympic
    ('93e62a27-c430-5c18-a378-ab3050f1df26'::uuid, 'Australia'),  -- Sydney United 58
    ('18992b7a-9ee8-5cfc-9197-4d6e76cf65ca'::uuid, 'New Zealand'),  -- Wellington Phoenix
    ('3b8f66ed-dd9e-5187-a712-4fc1f7e40937'::uuid, 'New Zealand'),  -- Wellington Phoenix
    ('fa3e86c2-bbb0-58d8-868c-6ca826a3b67b'::uuid, 'New Zealand'),  -- Wellington Phoenix
    ('9bc3a172-7478-55b3-8fe5-8e6364e1f42e'::uuid, 'Australia'),  -- Western City Rangers
    ('0d078800-e13f-5f0e-bb9f-e951525a5573'::uuid, 'Australia'),  -- Western Sydney Wanderers FC
    ('6e324ff8-f233-5bee-a74b-fe1dd959a769'::uuid, 'Australia'),  -- Western Sydney Wanderers FC
    ('f0f57b34-2209-5be6-9721-b3cc409af678'::uuid, 'Australia'),  -- Western United FC
    ('296cd9fa-a582-5683-97c4-a0413482d32d'::uuid, 'Australia'),  -- Wollongong United
    ('01f0e82e-feeb-58c0-95a3-052e11be23e7'::uuid, 'Australia'),  -- Wollongong Wolves
    ('98b6fb83-a674-566a-97fd-e80db48076f0'::uuid, 'Austria'),  -- Altach
    ('1f99c5cd-42dc-52a6-a49e-1cc497fb1a89'::uuid, 'Austria'),  -- Austria Wien
    ('edeee380-e9ff-5aa9-b9b0-2a8059436c56'::uuid, 'Austria'),  -- Austria Wien
    ('1a2a1423-19b5-5411-958b-4ee3b1250e80'::uuid, 'Austria'),  -- FC Hertha Wels
    ('017479e9-7d72-5217-a693-f38da77ea049'::uuid, 'Austria'),  -- Grazer AK
    ('58d8a0ea-0365-5447-a018-38c3a4f7f111'::uuid, 'Austria'),  -- Grazer AK
    ('afedad0e-60cd-5958-9799-13ab7d7eee25'::uuid, 'Austria'),  -- Hartberg
    ('857c5f8d-5194-5f98-8417-075c4fd2cd14'::uuid, 'Austria'),  -- Kapfenberger SV
    ('315dc5bb-fb0f-5fd4-9a1c-57cf96e6eddd'::uuid, 'Austria'),  -- Ried
    ('912d0443-ac92-54f5-8943-660659116888'::uuid, 'Austria'),  -- Ried
    ('a13af989-af83-5215-a30e-96b455ba98b4'::uuid, 'Austria'),  -- Salzburg
    ('c42a61e8-ab89-5dce-bfcb-fda6428f3849'::uuid, 'Austria'),  -- Salzburg
    ('90db2379-5a08-5273-80e8-75be121f57f2'::uuid, 'Austria'),  -- Sturm Graz
    ('cfb6143b-c1a6-584d-a66d-a84c0a5f13a4'::uuid, 'Austria'),  -- Sturm Graz
    ('72528597-59dd-5af9-a82a-4a97ba99b42f'::uuid, 'Austria'),  -- SW Bregenz
    ('21a66257-4beb-5e38-8a20-fcf73ee108fc'::uuid, 'Austria'),  -- WSG Tirol
    ('d7eb38bd-e55b-5387-8d03-a8be55c3389d'::uuid, 'Austria'),  -- WSG Tirol
    ('f9863e34-44ec-5e9b-87cb-576836e5ad1d'::uuid, 'Azerbaijan'),  -- Araz PFK
    ('8e097dcc-af74-57c4-b3b6-10034416e5a1'::uuid, 'Azerbaijan'),  -- FC Kapaz
    ('1cbcc7b3-a9c9-5d3a-a6c5-a44fe0329cdf'::uuid, 'Azerbaijan'),  -- FK Neftchi
    ('959bcfd7-d659-5d85-ab62-63ccd8d49b6c'::uuid, 'Azerbaijan'),  -- FK Qabala
    ('c98d37eb-5a34-5db4-8666-46851e7a0b53'::uuid, 'Azerbaijan'),  -- Imisli FK
    ('50a68bb6-1da2-5c07-8c75-7b04e718990f'::uuid, 'Azerbaijan'),  -- Qarabağ FK
    ('52aa54b6-385a-59f8-9d44-9a6551fd05b6'::uuid, 'Azerbaijan'),  -- Sabah FK
    ('96b8cfa6-391a-592c-a059-008f14988cde'::uuid, 'Azerbaijan'),  -- Shafa
    ('5cda67dd-17f9-557c-a1f8-4c1a58c7a69d'::uuid, 'Azerbaijan'),  -- Shamakhi FK
    ('1f091d21-4eb6-5ba8-bc89-7b3a16c29298'::uuid, 'Azerbaijan'),  -- Sumqayıt
    ('6420f09e-7fd8-5415-acda-996862b78738'::uuid, 'Azerbaijan'),  -- Zira
    ('ea9d65b7-9301-572c-a5e3-6bd6e4058da7'::uuid, 'Bangladesh'),  -- Abahani Limited
    ('bcb6c5a8-3695-58ed-b626-3f3817267b67'::uuid, 'Bangladesh'),  -- Arambagh
    ('f8dc14c9-16b0-5a90-8943-4bb2928b6206'::uuid, 'Bangladesh'),  -- Bangladesh Police
    ('e067c9ad-f225-5764-9feb-cc7fcf524141'::uuid, 'Bangladesh'),  -- Bashundhara Kings
    ('6a8adb2a-82cf-56ed-9b96-9c6918c047c7'::uuid, 'Bangladesh'),  -- Brothers Union
    ('dd160870-dc88-5de2-aac0-55b63d0ada1b'::uuid, 'Bangladesh'),  -- Chattogram City
    ('d30e0eac-cf6b-5799-94b9-5f0c3c9eff3b'::uuid, 'Bangladesh'),  -- City Club
    ('33131348-ed43-5525-a5b8-d59419e94a3f'::uuid, 'Bangladesh'),  -- Dhaka Wanderers
    ('1c09421f-ddb2-529a-9834-e652a34e2d9a'::uuid, 'Bangladesh'),  -- Fakirerpool
    ('1888b4a0-ae54-598c-8c08-51296143f5ed'::uuid, 'Bangladesh'),  -- Fortis
    ('c9b0eca0-deea-5f30-8bb7-0fd3412a43a2'::uuid, 'Bangladesh'),  -- Mohammedan
    ('0bd3ab8c-c1e0-5a75-97ed-b59d52aeb5a3'::uuid, 'Bangladesh'),  -- PWD SC
    ('77cbd6f9-257f-597f-aac0-92b9660796d6'::uuid, 'Bangladesh'),  -- Rahmatgonj MFS
    ('f8056edb-916e-5859-943c-cabed8f03120'::uuid, 'Bangladesh'),  -- Sheikh Jamal FC
    ('c21ed25d-8681-556d-8b65-7982d266c2ba'::uuid, 'Bangladesh'),  -- Sheikh Russel KC
    ('4da3e295-dd21-54c3-9d31-d5701b208f14'::uuid, 'Belarus'),  -- Arsenal Dzerzhinsk
    ('3d5590b5-6aec-5ae3-9fd3-824fa35279f1'::uuid, 'Belarus'),  -- Baranovichi
    ('796efada-6747-5054-9b3a-fa9cf9234182'::uuid, 'Belarus'),  -- Belshina Bobruisk
    ('6304157c-c986-55a6-ac2e-faa2cae41261'::uuid, 'Belarus'),  -- Dinamo Minsk
    ('0da79487-cff6-55e3-be26-5f476713fe23'::uuid, 'Belarus'),  -- Dnyapro Mogilev
    ('a184b136-da00-56fc-8097-8790f4b6bb76'::uuid, 'Belarus'),  -- Dynamo Brest
    ('4e92dccc-17d1-5efe-9ca1-53a6ec92c47a'::uuid, 'Belarus'),  -- FK Vitebsk
    ('80b7b215-2cb5-5b72-8294-29e321bd6041'::uuid, 'Belarus'),  -- Isloch
    ('8541e27e-1dd6-506b-8865-c69a7c48982e'::uuid, 'Belarus'),  -- Naftan Novopolotsk
    ('d37bb31b-fe05-5f8b-88e5-16c52a5013b0'::uuid, 'Belarus'),  -- Neman Grodno
    ('9c69bb01-8ede-5517-993e-5a5c35eb4ff5'::uuid, 'Belgium'),  -- Anderlecht
    ('509f27d7-d11e-54d7-a793-45d55bfda5fc'::uuid, 'Belgium'),  -- Belisia Bilzen
    ('7db1d161-c9f3-53c4-b794-4c231c385d9f'::uuid, 'Belgium'),  -- Boom
    ('a8f5c87d-87de-55d5-921e-9ff39b4abaa4'::uuid, 'Belgium'),  -- Cercle Brugge
    ('abc629b6-da7b-513b-afaf-57a0899c799e'::uuid, 'Belgium'),  -- Cercle Brugge
    ('1a8dc75e-52ca-5b51-9083-4097fa07ac68'::uuid, 'Belgium'),  -- Club Brugge
    ('2fdffcf3-14f7-53c7-8e77-f3c945fefed9'::uuid, 'Belgium'),  -- De Kempen
    ('63fbf7a9-0f36-5b54-b834-f95d9a36bdf8'::uuid, 'Belgium'),  -- Dessel
    ('d0316605-dcaf-5da4-bd64-c15838b0bd0f'::uuid, 'Belgium'),  -- Diegem
    ('c7ed2bc7-a60a-5a4e-8453-d0cf5c273b47'::uuid, 'Belgium'),  -- Diksmuide Oostende
    ('913b7c3c-66f2-528d-8006-a0015472d330'::uuid, 'Belgium'),  -- Genk
    ('f4fb07ee-3122-5154-8cc4-ab4513a5a4b5'::uuid, 'Belgium'),  -- Gent
    ('40cc8c7f-7187-57dc-9578-e087c59133d6'::uuid, 'Belgium'),  -- Hamme
    ('689fbb13-ddee-5e84-b196-d23d8bf7fddd'::uuid, 'Belgium'),  -- Heist
    ('38aba68e-a517-5c72-8b4f-5e6dd1d3a155'::uuid, 'Belgium'),  -- Hoogstraten
    ('7a7a8272-557d-5c74-87f8-16297a767251'::uuid, 'Belgium'),  -- Houtvenne
    ('6c11ae19-6b5d-5b18-8e3e-a8e12d818bee'::uuid, 'Belgium'),  -- Knokke
    ('efe934fe-1790-5e7f-b995-333fe294a82d'::uuid, 'Belgium'),  -- Kortrijk
    ('0916dd36-e61d-5d4c-acfe-33d7283ea441'::uuid, 'Belgium'),  -- KRC Harelbeke
    ('46cccd4f-ae2a-5116-83ea-d7b22792f677'::uuid, 'Belgium'),  -- KRC Mechelen
    ('9d8d15b0-90fd-5312-8e37-a3ba8a9bc904'::uuid, 'Belgium'),  -- KV Mechelen
    ('fde97b55-a66a-51a4-baa4-ac40e06c5606'::uuid, 'Belgium'),  -- KV Mechelen
    ('a90b3812-3099-5c2e-aa72-2d8662082f07'::uuid, 'Belgium'),  -- Leuven B
    ('5f99069f-a1b3-5487-9cdc-c793c104ef8d'::uuid, 'Belgium'),  -- Leuven W
    ('85cf34e0-ccc0-55fc-9767-982189df7d51'::uuid, 'Belgium'),  -- Lommel
    ('c81083b0-fe2a-52ca-830c-9a5e58b0150e'::uuid, 'Belgium'),  -- Lommel
    ('4133f7ff-0aac-50ce-b2ce-20c3cd00403c'::uuid, 'Belgium'),  -- Lyra-Lierse
    ('ef8762d9-cc4b-5713-b89b-0b320ca4ae35'::uuid, 'Belgium'),  -- Mandel United
    ('02596e01-e985-5918-8492-f86b1f629748'::uuid, 'Belgium'),  -- Merelbeke
    ('3f13a149-2311-5c4e-a029-5823b9572b0a'::uuid, 'Belgium'),  -- Nijlen
    ('63a00028-9ff2-56cd-955a-7a45bc82c4ad'::uuid, 'Belgium'),  -- OH Leuven
    ('ddd7c35e-fbbd-55e2-845f-5c53055dff76'::uuid, 'Belgium'),  -- OH Leuven
    ('f620daf3-aa86-59a9-be92-c3aa94de3bfc'::uuid, 'Belgium'),  -- Oostkamp
    ('bd7af8df-c7ad-5b1a-8e0d-839be69ca77b'::uuid, 'Belgium'),  -- RAAL La Louvière
    ('d5aec004-b15d-5806-988a-3fdca619ddf2'::uuid, 'Belgium'),  -- RAAL La Louvière
    ('a2cdc08b-f2ac-55cb-b616-2aec47462bb9'::uuid, 'Belgium'),  -- Rotselaar
    ('6d9c0559-4de9-5fde-af09-f154f922eb53'::uuid, 'Belgium'),  -- Royal Antwerp
    ('dd3e5672-fe91-5f5a-94ef-6efa97e2c772'::uuid, 'Belgium'),  -- Royal Antwerp
    ('5630efe4-3659-5be6-a966-62a7c4e9fb6e'::uuid, 'Belgium'),  -- SK Beveren
    ('81f9e39c-d6dd-5b5a-bbb7-ab5ca7686715'::uuid, 'Belgium'),  -- SK Beveren
    ('5e45e096-5e90-5d94-a220-1022ba4cda32'::uuid, 'Belgium'),  -- SK Roeselare
    ('d8db7e90-a4c0-5a3d-8a8e-4140740024df'::uuid, 'Belgium'),  -- Sporting Charleroi
    ('f4c02e04-5882-574d-afe8-0496a179c0b1'::uuid, 'Belgium'),  -- Sporting Charleroi
    ('1d5d4455-366a-5f2b-b1fe-a2fa32743323'::uuid, 'Belgium'),  -- Standard Liège
    ('535afe84-d5ab-5144-b3c9-d02fd87fd707'::uuid, 'Belgium'),  -- Standard Liège
    ('022856ff-f32e-5896-ba2c-b849c630b46f'::uuid, 'Belgium'),  -- St.Truiden
    ('977d8900-f8cf-5639-acdb-2d48ddb82d13'::uuid, 'Belgium'),  -- St.Truiden
    ('b3961cbf-b4c6-5fdf-b2c8-83253476f3d3'::uuid, 'Belgium'),  -- Thes Sport
    ('1c598ea4-7970-5775-807a-3186fbeaf940'::uuid, 'Belgium'),  -- Tienen
    ('33652945-3578-5787-98bf-90716b7c4e71'::uuid, 'Belgium'),  -- Union St.Gilloise
    ('51a61129-68ca-5f0e-a345-92470ea24685'::uuid, 'Belgium'),  -- Union St.Gilloise
    ('871dae33-1928-5d4b-bca5-e57c7bc1dc82'::uuid, 'Belgium'),  -- Voorde Appelterre
    ('b44aacde-11b3-5abe-8064-817c1b9b4f2b'::uuid, 'Belgium'),  -- Wellen
    ('854e2bc0-2e4e-5d3a-8ec1-d83dd91f9a6a'::uuid, 'Belgium'),  -- Westerlo
    ('9916c280-0be4-52fd-9a96-3890ecb3994b'::uuid, 'Belgium'),  -- Westerlo
    ('644b8f45-dbe6-5766-a555-0317ff13a92d'::uuid, 'Belgium'),  -- Wetteren
    ('ceb091f9-9259-580e-b334-fe0d955254ed'::uuid, 'Belgium'),  -- Zelzate
    ('0e34d0d6-43d8-55d3-9a50-56699ad1835d'::uuid, 'Belgium'),  -- Zulte Waregem
    ('c62bb037-cc32-50a7-837f-d205e8c69395'::uuid, 'Bolivia'),  -- ABB
    ('03cd138e-936d-525e-bb96-e10c34766bfb'::uuid, 'Bolivia'),  -- Always Ready
    ('4ea2eded-cca9-5e86-a943-fdc71e2e0f08'::uuid, 'Bolivia'),  -- Always Ready
    ('c6d71547-36b5-509a-b4f0-f1862e3b116f'::uuid, 'Bolivia'),  -- CDT Real Oruro
    ('d65e4d8a-d8ae-5787-9d7f-20253b66b66b'::uuid, 'Bolivia'),  -- Guabirá
    ('f2036d9b-83da-5234-ad7a-59d96fd4aa3f'::uuid, 'Bolivia'),  -- Guabirá
    ('912d1ff8-71e9-534f-9fdd-be7c3937224f'::uuid, 'Bolivia'),  -- Gualberto Villarroel SJ
    ('a4c4fb52-7f37-5046-bc7f-eae6381c8793'::uuid, 'Bolivia'),  -- GV San José
    ('ee9f76a2-ee4f-5301-8274-6306315692e2'::uuid, 'Bolivia'),  -- Independiente
    ('934b1f61-db11-52e7-9a59-e111f3bd1ecb'::uuid, 'Bolivia'),  -- Independiente Petrolero
    ('de03bad8-0a88-5012-993a-ee97fa12eee9'::uuid, 'Bolivia'),  -- Nacional Potosi
    ('7517e473-cc73-5d16-85e6-ef0e6c4f87fd'::uuid, 'Bolivia'),  -- Oriente Petrolero
    ('58812dc7-7d4f-5a2d-9e2d-914f63a806bc'::uuid, 'Bolivia'),  -- Real Oruro
    ('9fe60090-3653-5dad-8105-86504c3d52b3'::uuid, 'Bolivia'),  -- Real Tomayapo
    ('80b4c066-d9ef-5336-ae78-44ec9cb12b71'::uuid, 'Bolivia'),  -- San Antonio Bulo Bulo
    ('5cc08e50-4d08-55a3-baf0-b60fb5d5718b'::uuid, 'Bolivia'),  -- Universitario de Vinto
    ('ee6fae11-8328-5d8e-b3b5-8cf78eb89816'::uuid, 'Bolivia'),  -- Universitario de Vinto
    ('5b8b0f99-5684-575d-bea7-5bd59a8d8d7a'::uuid, 'Bosnia and Herzegovina'),  -- Borac Banja Luka
    ('6f819a6d-76d9-5487-9368-311498a01340'::uuid, 'Bosnia and Herzegovina'),  -- BSK Banja Luka
    ('c0440f64-9c65-5828-b274-7ee656dfab8f'::uuid, 'Bosnia and Herzegovina'),  -- Čelik Zenica
    ('4dbe028e-bf6d-571f-942f-951c078d160b'::uuid, 'Bosnia and Herzegovina'),  -- FK Sarajevo
    ('ed3722c3-a7da-56bd-be73-748a6215abe0'::uuid, 'Bosnia and Herzegovina'),  -- FK Velež Mostar
    ('3558738c-7d08-5e39-bf8c-c023b74f8dff'::uuid, 'Bosnia and Herzegovina'),  -- Radnik Bijeljina
    ('5d81790f-8736-548e-84f0-c211a15c37c7'::uuid, 'Bosnia and Herzegovina'),  -- Široki Brijeg
    ('3692bbe8-87a6-5214-9fae-029fe5da3c86'::uuid, 'Bosnia and Herzegovina'),  -- Sloga Doboj
    ('1ab50931-4887-5705-9381-aad98d3c7d86'::uuid, 'Bosnia and Herzegovina'),  -- Željezničar
    ('99923e17-4dab-5d5a-b63b-146af283774a'::uuid, 'Bosnia and Herzegovina'),  -- Zrinjski Mostar
    ('021f2ad9-c292-5eb2-a1f4-efd90679898f'::uuid, 'Brazil'),  -- Athletic Club MG
    ('7fecd4b2-b4ba-57d6-8182-0027ab4c4cbf'::uuid, 'Brazil'),  -- Athletic Club MG
    ('1ef178f8-68ad-5363-8355-48fc6c830914'::uuid, 'Brazil'),  -- Botafogo
    ('46fbf0f4-6b35-5dcf-8d6d-425c7b089a61'::uuid, 'Brazil'),  -- Botafogo FR
    ('66c38e6a-9be2-58a8-b754-d5ddbbfbb207'::uuid, 'Brazil'),  -- Botafogo SP
    ('ef0fbc50-f341-5a07-b70e-e9f5bf47fb6d'::uuid, 'Brazil'),  -- Botafogo SP
    ('aa2a5801-3aa0-5baa-b019-01231e03e2ae'::uuid, 'Brazil'),  -- CA Mineiro
    ('63c49403-b426-5df4-a4c1-8d3947bb7ea5'::uuid, 'Brazil'),  -- CA Paranaense
    ('78f80b2a-4e62-5e53-85ad-1e4b2cf94966'::uuid, 'Brazil'),  -- Ceará
    ('c8d866b3-962c-5ca9-8386-4e6f607a2bd9'::uuid, 'Brazil'),  -- Ceará SC
    ('487f8aef-fe29-5323-bf48-01fb0807ecb1'::uuid, 'Brazil'),  -- Chapecoense
    ('2ad66b8b-b049-5386-a32d-c4b848a36605'::uuid, 'Brazil'),  -- Chapecoense AF
    ('fad0f63b-cdde-5f29-a77d-0b209d531dce'::uuid, 'Brazil'),  -- Clube do Remo
    ('6d39d544-4f53-532b-91b4-202cc32f8f11'::uuid, 'Brazil'),  -- Coritiba FBC
    ('07ff5974-37ed-50cc-87bb-f4be247d1a16'::uuid, 'Brazil'),  -- CRB
    ('350d7243-a589-5e1c-a971-61440c0a69de'::uuid, 'Brazil'),  -- CR Flamengo
    ('23245bf6-552d-52cb-b525-4a43f9b82139'::uuid, 'Brazil'),  -- Criciúma
    ('20a3f688-a596-5f75-96aa-0af904763cf8'::uuid, 'Brazil'),  -- Cruzeiro
    ('b44bdea4-d799-5446-b0c3-617eac2f5259'::uuid, 'Brazil'),  -- Cruzeiro
    ('90f6814f-76df-55b5-b8d3-5849629481e6'::uuid, 'Brazil'),  -- Cruzeiro EC
    ('f8e0e08b-d1d6-5fbc-84b8-fa8c152da79a'::uuid, 'Brazil'),  -- CR Vasco da Gama
    ('a278c09a-090a-51f1-9c37-cabba6607677'::uuid, 'Brazil'),  -- EC Bahia
    ('17c4fbca-46e0-51bf-993a-384215644e20'::uuid, 'Brazil'),  -- EC Juventude
    ('28172da9-d517-5039-a561-3e4f7b7713f1'::uuid, 'Brazil'),  -- EC Vitória
    ('92fb7e6b-776c-579e-987f-53b4ec905d94'::uuid, 'Brazil'),  -- Fluminense FC
    ('78947f21-b1fc-5758-b859-b597cb68b448'::uuid, 'Brazil'),  -- Fortaleza
    ('b0c09481-b3d2-589e-8d50-2d3e5561c30a'::uuid, 'Brazil'),  -- Fortaleza EC
    ('416b5538-4c32-5ebc-b5a3-28b4c7b7e305'::uuid, 'Brazil'),  -- Grêmio FBPA
    ('aec22a19-7788-5a1e-a246-cd41140c8b71'::uuid, 'Brazil'),  -- Londrina
    ('c4e93380-52b2-5c2c-af89-ed7abacaf612'::uuid, 'Brazil'),  -- Londrina
    ('913d8800-ab77-597b-97d9-3697e028497d'::uuid, 'Brazil'),  -- Mirassol FC
    ('5036eb71-38aa-56d9-a062-69d7f9a1c8d1'::uuid, 'Brazil'),  -- Náutico
    ('43d4a3f7-cebe-57cb-88f0-09ed7e905cb8'::uuid, 'Brazil'),  -- Novorizontino
    ('93e1db37-ab7e-5608-96e8-5b5635fdb002'::uuid, 'Brazil'),  -- RB Bragantino
    ('f6e50fd1-017c-5fba-8f31-ff66be3e06a7'::uuid, 'Brazil'),  -- RB Bragantino
    ('a9b7d9b7-bd99-52f8-84b8-797eb5f428e0'::uuid, 'Brazil'),  -- Remo
    ('3ed66900-48cd-5236-8cde-21533b40c43b'::uuid, 'Brazil'),  -- São Paulo FC
    ('e2c6f698-cd94-556a-9550-23319995f8fd'::uuid, 'Brazil'),  -- SC Corinthians Paulista
    ('484cdc5a-66bf-50c7-b5ae-51c7f014c921'::uuid, 'Brazil'),  -- SC Internacional
    ('2d4105e5-7999-5fb1-b884-f8680705c592'::uuid, 'Brazil'),  -- SC Recife
    ('d3a0aaa4-0bb3-51c6-94f7-96fdc44a4441'::uuid, 'Brazil'),  -- SE Palmeiras
    ('4a128894-c6b1-5ca2-8af4-0ab9c262119b'::uuid, 'Brazil'),  -- Sport Recife
    ('e39df9d1-c93a-5f89-bf16-7337fbd99dd1'::uuid, 'Brazil'),  -- Vasco da Gama
    ('7e4b9f7a-a8e4-51e8-b407-588e9fe1c45a'::uuid, 'Brazil'),  -- Vila Nova
    ('603f30df-85b6-58d8-b868-0be09876891a'::uuid, 'Bulgaria'),  -- Arda Kardzhali
    ('dd302a7a-278f-5a1f-96d7-a129abf5cd14'::uuid, 'Bulgaria'),  -- Belasitsa Petrich
    ('1377d5fc-03ed-52e7-b676-785077128a12'::uuid, 'Bulgaria'),  -- Beroe
    ('0294a87b-2d3c-55af-8d0a-1d17c7318b57'::uuid, 'Bulgaria'),  -- Botev Plovdiv
    ('5d7ef389-3f62-54dc-9ccd-8b02ccc7886b'::uuid, 'Bulgaria'),  -- Botev Plovdiv II
    ('911d873f-2e28-5151-8072-e97309a4b5c5'::uuid, 'Bulgaria'),  -- Botev Vratsa
    ('f3c19ed5-a269-550b-82f8-61d54ae23ca4'::uuid, 'Bulgaria'),  -- Cherno More Varna
    ('83b63d11-ed14-5857-a94e-2aa8020899f1'::uuid, 'Bulgaria'),  -- CSKA 1948
    ('d42f5e03-dcd8-54a4-a04b-166375a89bc8'::uuid, 'Bulgaria'),  -- CSKA 1948 II
    ('727eb791-cbae-560a-8639-2a35455da3f8'::uuid, 'Bulgaria'),  -- CSKA Sofia
    ('07e720ee-74fe-5508-94fe-8e35acac1de9'::uuid, 'Bulgaria'),  -- Dobrudzha Dobrich
    ('7dade107-86db-5749-8102-c2d7ece14462'::uuid, 'Bulgaria'),  -- Dunav Ruse
    ('a450d7cc-3405-5756-98c4-b8ffac79dd50'::uuid, 'Bulgaria'),  -- Etar
    ('d4ab0fe9-451e-54de-abbc-f9a7c48caf62'::uuid, 'Bulgaria'),  -- FC Chernomorets Burgas
    ('85a960fa-b585-56a9-a5c5-78645093a7cc'::uuid, 'Bulgaria'),  -- Fratria
    ('9650a567-dd58-5950-9517-2f9f49dfe007'::uuid, 'Bulgaria'),  -- Hebar
    ('9a1e644a-2d51-5b07-8048-ddf6fc9f10f9'::uuid, 'Bulgaria'),  -- Levski Sofia
    ('21a9270f-e344-535b-96ec-e9221d524a8b'::uuid, 'Bulgaria'),  -- Lokomotiv Gorna Oryahovitsa
    ('ff0f54f7-3261-542b-b4e1-3fd4e098e2b5'::uuid, 'Bulgaria'),  -- Lokomotiv Plovdiv
    ('887c2eb3-92e8-5d33-972d-5ff5984b5c7a'::uuid, 'Bulgaria'),  -- Lovech
    ('bbb1e158-d37a-5812-9b1a-c987e8656734'::uuid, 'Bulgaria'),  -- Ludogorets Razgrad
    ('c74ca907-620d-5949-b2e2-ec296f856fd9'::uuid, 'Bulgaria'),  -- Ludogorets Razgrad II
    ('88d57b59-c71e-526b-a12e-1e7b241a0f19'::uuid, 'Bulgaria'),  -- Marek Dupnitsa
    ('df81b66f-37d4-5017-b389-330a859a8174'::uuid, 'Bulgaria'),  -- Minyor Pernik
    ('8cb42819-f56d-5957-98da-ff5fffdedd6c'::uuid, 'Bulgaria'),  -- Montana
    ('b44b448e-5269-5b00-87d0-d0f41fab9e1c'::uuid, 'Bulgaria'),  -- Nesebar
    ('548b1baa-30e6-5c50-be1a-d9aad2d7567d'::uuid, 'Bulgaria'),  -- PFC CSKA Sofia II
    ('839cff96-710e-5df4-b3bc-d2337b6ee406'::uuid, 'Bulgaria'),  -- PFC Lokomotiv Sofia 1929
    ('91193e84-4665-56b5-9292-2015c1aa15d7'::uuid, 'Bulgaria'),  -- Pirin Blagoevgrad
    ('3e6a2770-a9c6-5d3c-94ed-d1179e4e346b'::uuid, 'Bulgaria'),  -- Rilski Sportist
    ('0a6f96b7-1aae-5062-b39b-1cc6a1840db0'::uuid, 'Bulgaria'),  -- Septemvri Sofia
    ('b2f3aeeb-68df-5e0a-afcd-b54ce6a9eadc'::uuid, 'Bulgaria'),  -- Slavia Sofia
    ('d4f329f3-7c35-5d72-8f84-aec7446b05b1'::uuid, 'Bulgaria'),  -- Spartak Pleven
    ('62983489-b4ea-5033-abba-afb45d5882d3'::uuid, 'Bulgaria'),  -- Spartak Varna
    ('c7a32f39-ab20-5c20-a03c-79f7ee48c1a6'::uuid, 'Bulgaria'),  -- Sportist Svoge
    ('0f99d753-3f64-543b-829d-14891778e889'::uuid, 'Bulgaria'),  -- Strumska Slava
    ('1daf7fe3-925b-52de-b5f0-6807334faf1d'::uuid, 'Bulgaria'),  -- Vihren Sandanski
    ('e705f2aa-c2ee-552f-a364-b8970d23fec2'::uuid, 'Bulgaria'),  -- Yantra
    ('3bea8ab6-6ac4-58ff-be48-c319adf8544e'::uuid, 'Cambodia'),  -- Angkor Tiger
    ('af7fe329-0831-5667-b4a0-c2d2125d25f3'::uuid, 'Cambodia'),  -- Boeung Ket
    ('edc1af61-6fd0-505e-9c6e-170195440130'::uuid, 'Cambodia'),  -- Dangkor
    ('09de8dad-e76c-5ab2-91a7-2d024ca5aeac'::uuid, 'Cambodia'),  -- Kirivong Sok Sen Chey
    ('90be839a-2886-5868-a02b-f52f42c12cba'::uuid, 'Cambodia'),  -- Life FC
    ('bdc4658f-6927-5d44-8492-42fe68664946'::uuid, 'Cambodia'),  -- Moi Kompong Dewa
    ('2e821971-9729-5d6b-94ac-986081ee5d09'::uuid, 'Cambodia'),  -- NagaWorld
    ('1761b25b-9f71-5a7f-9efe-fcddaa51bd10'::uuid, 'Cambodia'),  -- Phnom Penh Crown
    ('1503548a-f370-5b69-a964-bc8b3a594cf0'::uuid, 'Cambodia'),  -- Svay Rieng
    ('89d8fdab-cd4a-5ddd-9dff-51f7c519940a'::uuid, 'Cambodia'),  -- Tiffy Army
    ('4f91b610-b288-537c-ac86-5e9a09d9655f'::uuid, 'Cambodia'),  -- Visakha
    ('2db17109-72e8-5fad-b082-c05a81c38418'::uuid, 'Canada'),  -- Atlético Ottawa
    ('5662f7cb-0c4a-53d6-8bf5-6db0d4aa0c5f'::uuid, 'Canada'),  -- Cavalry FC
    ('9aa0cd33-2b43-5911-9b4b-b2d53f35b63f'::uuid, 'Canada'),  -- Forge FC
    ('114cd3fb-87ef-5947-acad-d3d057adcf6a'::uuid, 'Canada'),  -- Supra du Québec
    ('b4fd38d7-47aa-5b55-8473-3ba46fcceac9'::uuid, 'Canada'),  -- Supra du Québec
    ('9653ee8f-88a9-52ed-91dc-38e2b365736c'::uuid, 'Chile'),  -- Antofagasta
    ('0df3295e-cfa0-5665-81aa-93463b92314f'::uuid, 'Chile'),  -- Audax Italiano
    ('280e1e1b-5735-565b-b483-a6c1d2c43418'::uuid, 'Chile'),  -- Colo Colo
    ('28553420-e2e5-5171-b066-5f696654a873'::uuid, 'Chile'),  -- Coquimbo Unido
    ('48fb8b88-4978-5511-9d6a-e879eff128a1'::uuid, 'Chile'),  -- Deportes Concepción
    ('e7a6bf35-628b-54f1-aece-03771793cd46'::uuid, 'Chile'),  -- Deportes Concepción
    ('1381db26-b883-5be1-9dae-26b4b01b678f'::uuid, 'Chile'),  -- Deportes Iquique
    ('91e3ceb7-a723-505d-a360-27eb1c789b7b'::uuid, 'Chile'),  -- Deportes Limache
    ('ca454a85-2bb8-5198-81eb-995fb1d12a34'::uuid, 'Chile'),  -- Deportes Recoleta
    ('16d68478-2179-5826-b52f-3708bb32165c'::uuid, 'Chile'),  -- Deportes Santa Cruz
    ('4085d2c2-9362-54da-9b38-ce47edb734e2'::uuid, 'Chile'),  -- Everton
    ('ce110e85-98ac-5b3b-90d6-becedcf18cab'::uuid, 'Chile'),  -- Everton CD
    ('2c586528-ed74-5de2-a8e5-d9371c049ac8'::uuid, 'Chile'),  -- Huachipato
    ('4917bc2d-2434-5884-9c47-1a3e1cc299ea'::uuid, 'Chile'),  -- La Serena
    ('60f7e080-f546-53fd-bc88-2bd6719781e8'::uuid, 'Chile'),  -- La Serena
    ('80a53556-4f0e-5c5a-a304-fd0e2aa68e1c'::uuid, 'Chile'),  -- Ñublense
    ('cb13c830-db3c-5fcd-9c63-13a7a6ba8e74'::uuid, 'Chile'),  -- Ñublense
    ('44ebf2eb-3f1b-5a4b-96a5-b8c4b7e72846'::uuid, 'Chile'),  -- Palestino
    ('bacc16c5-709e-557c-b656-6a376fd6e106'::uuid, 'Chile'),  -- Rangers
    ('2da2104c-767b-597f-a10d-c751e5119cd2'::uuid, 'Chile'),  -- San Luis
    ('b0d80015-a186-5927-a813-aaa14175e12d'::uuid, 'Chile'),  -- San Marcos
    ('c6f38ad6-abe6-51a4-8431-74fd1c12c037'::uuid, 'Chile'),  -- Santiago Wanderers
    ('56677067-9c86-5e30-a8ea-4c700ba8a87c'::uuid, 'Chile'),  -- Unión Española
    ('d4e93b7f-c12c-5bd7-b3b9-629a48632b78'::uuid, 'Chile'),  -- Unión La Calera
    ('e6b8f759-4ab7-575e-bd87-0e62e5a913f0'::uuid, 'Chile'),  -- Unión La Calera
    ('556824c0-d7a3-543a-a5d5-23268ea6dfd7'::uuid, 'Chile'),  -- Universidad Católica
    ('c5be916b-a8ac-5782-a474-e3365863b567'::uuid, 'Chile'),  -- Universidad de Chile
    ('ebd65403-6ffc-592d-84a1-e14071cb7023'::uuid, 'Chile'),  -- Universidad de Chile
    ('33c3175e-c267-5abf-992c-ec9634d0cc09'::uuid, 'China'),  -- Beijing Guoan
    ('b6c47098-ae4f-567a-9cce-718ee5f7ff82'::uuid, 'China'),  -- Changchun Yatai
    ('38f91bb0-1fbc-5ebb-a317-0486d25bf443'::uuid, 'China'),  -- Dalian K'un City
    ('1e4d86e8-189b-51fc-b4a7-88e17ae1f495'::uuid, 'China'),  -- Dingnan United
    ('fabf3648-ca08-5f0a-b267-bf478b047350'::uuid, 'China'),  -- Foshan Nanshi
    ('10a69c2d-02c4-5e4e-956d-dcf15fe747f5'::uuid, 'China'),  -- Guangdong GZ-Power
    ('c0e2228c-927a-5d16-aebe-fba4f438d8c9'::uuid, 'China'),  -- Guangxi Hengchen
    ('08e22ed3-0c87-533a-b2ce-3f7a7dbcd2fe'::uuid, 'China'),  -- Meizhou Hakka
    ('5c86f09a-e4c7-5086-a884-ef19d183cd3d'::uuid, 'China'),  -- Nanjing City FC
    ('988233f2-24c4-5530-bccf-3557205dfcb4'::uuid, 'China'),  -- Nantong Zhiyun FC
    ('d7448dbc-a7d4-587f-9fbd-7ce213262cd0'::uuid, 'China'),  -- Ningbo Professional
    ('f6ba8996-7d31-55aa-a7ae-2dea21a28621'::uuid, 'China'),  -- Shaanxi Union
    ('788f1c8a-2eb9-5be5-8616-7effce3ba914'::uuid, 'China'),  -- Shanghai Port
    ('c58e0ee3-f2e5-5642-b776-2e49f0c10ede'::uuid, 'China'),  -- Shanghai Port
    ('743f31a2-03c7-5469-9e27-39029fa84bc6'::uuid, 'China'),  -- Shanghai Shenhua
    ('dd6c5f85-c0f4-5ba4-99d2-765c0ef5baeb'::uuid, 'China'),  -- Shenzhen Juniors
    ('6be39c6a-ca54-55ec-908d-1f153028f445'::uuid, 'China'),  -- Shijiazhuang Gongfu
    ('3980c6db-7072-59b8-b162-e438fe3cc2a4'::uuid, 'China'),  -- Suzhou Dongwu
    ('6ae7fff1-2452-5060-b09e-b1b9d76bae1f'::uuid, 'China'),  -- Wuxi Wugo
    ('b48f03ed-be9a-58fc-8a8d-04b7a6476142'::uuid, 'China'),  -- Yanbian Longding
    ('70a92e93-e561-5dbc-9eba-d987d21eed84'::uuid, 'China'),  -- Yunnan Yukun
    ('b290a270-6017-5117-84f5-5558d6bf8ab4'::uuid, 'China'),  -- Zhejiang Professional
    ('b5ce52e6-62c5-54e3-9a56-8b24c67057ce'::uuid, 'Colombia'),  -- Águilas Doradas
    ('da44f454-1f30-52ff-adc9-9cc59b9bc4e8'::uuid, 'Colombia'),  -- Águilas Doradas
    ('04120251-fcb1-5220-89c6-2f9cd9888fb6'::uuid, 'Colombia'),  -- Alianza
    ('012f5f4f-5d98-5bb0-b8c2-297ab698f741'::uuid, 'Colombia'),  -- Alianza FC
    ('1465b438-a8ce-55f1-b8dd-39dff7caffaa'::uuid, 'Colombia'),  -- América de Cali
    ('ae15adf5-4fb0-583b-964a-51f455593bc5'::uuid, 'Colombia'),  -- Atlético Bucaramanga
    ('96573e1a-eb97-50ed-a236-d3dfe5a6ef56'::uuid, 'Colombia'),  -- Atlético Nacional
    ('9a704f21-d2e7-5ddb-a46f-b747141bd131'::uuid, 'Colombia'),  -- Atlético Nacional
    ('b3efd693-596c-5817-b84e-2d1d641b2377'::uuid, 'Colombia'),  -- Barranquilla FC
    ('5368dac2-8c51-5f77-899f-37023422c42c'::uuid, 'Colombia'),  -- Boca Juniors de Cali
    ('df150d79-b3fe-5533-abd2-8e1785ac0c3e'::uuid, 'Colombia'),  -- Boyacá Chicó
    ('caacef5e-a52c-5e9d-9b19-9b7f1b71e219'::uuid, 'Colombia'),  -- Bucaramanga
    ('566f65b2-261a-53de-84a2-db01091304cf'::uuid, 'Colombia'),  -- CD Jaguares
    ('cd2e4fb3-520e-51bd-8d98-6c348898a6ed'::uuid, 'Colombia'),  -- Deportes Quindío
    ('a6ce6bff-455b-5e6d-bd1c-9990beb95efe'::uuid, 'Colombia'),  -- Deportes Tolima
    ('153b38e4-7a49-5da5-ac98-2628358304cb'::uuid, 'Colombia'),  -- Deportivo Cali
    ('afb2c5b1-91bd-51b5-b72c-6f9db11b831b'::uuid, 'Colombia'),  -- Deportivo Cali
    ('046f1aef-7315-5b85-a203-64295c7e43f4'::uuid, 'Colombia'),  -- Deportivo Pasto
    ('0c8ff14d-e2a0-5898-b86a-d16ba0ced8b2'::uuid, 'Colombia'),  -- Deportivo Pereira
    ('96475b47-059e-5df4-9a4c-0a56964221d0'::uuid, 'Colombia'),  -- Deportivo Pereira
    ('65d4d7c9-e276-5131-8fc9-5329ab766d4b'::uuid, 'Colombia'),  -- Envigado
    ('52f77b7f-1d63-5291-b6a5-7391476e3304'::uuid, 'Colombia'),  -- Independiente Medellín
    ('e4273a34-fc14-5811-a76a-1006c66a25b3'::uuid, 'Colombia'),  -- Independiente Santa Fe
    ('d81fe77c-cb0e-5a59-9e92-66fba29b6f30'::uuid, 'Colombia'),  -- Independiente Valle del Cauca
    ('56a3a56c-4975-56bf-825f-786d6f1ce0df'::uuid, 'Colombia'),  -- Inter Bogotá
    ('a5137788-9ea7-5b19-9f8c-bf5fd03dc283'::uuid, 'Colombia'),  -- Internacional FC de Palmira
    ('4fdc51ea-91f9-5d08-8119-861ac77c1937'::uuid, 'Colombia'),  -- Junior
    ('737b0881-131f-53ed-9707-325c934c388d'::uuid, 'Colombia'),  -- Llaneros
    ('bd772040-73be-5586-bd61-d04b10589dea'::uuid, 'Colombia'),  -- Once Caldas
    ('a098a471-15ea-5e90-9497-e0ec82b457a9'::uuid, 'Colombia'),  -- Orsomarso
    ('04550b06-076e-5ac2-a9f9-150930cd260d'::uuid, 'Colombia'),  -- Santa Fe
    ('f646ed73-8fd7-5825-a0d7-47c900f15863'::uuid, 'Colombia'),  -- Tigres FC
    ('437f4505-275b-581c-8fa2-796c4cc9e14a'::uuid, 'Colombia'),  -- Tolima
    ('d5ec905b-0684-5b53-a669-6c562db04624'::uuid, 'Congo'),  -- AS BNG
    ('d3940a7c-f9e0-53c4-a4fa-8181ef8898f0'::uuid, 'Congo'),  -- CARA Brazzaville
    ('c213085a-33b6-50a7-8c52-762f71dedc35'::uuid, 'Congo'),  -- Cheminots
    ('32ecd43c-b5db-50ab-9d40-89ce3e91b1aa'::uuid, 'Congo'),  -- Etoile du Congo
    ('cd759080-caa3-5757-8653-7e40cea27605'::uuid, 'Congo'),  -- Juk
    ('1f92e388-7dac-56d0-9b7d-ec8494ee7da3'::uuid, 'Congo'),  -- KFA
    ('5c8258f6-cdd8-58e8-8619-1cf416c41d35'::uuid, 'Congo'),  -- Kondzo
    ('cba3845f-40ad-57c0-9854-1368fd1dfef9'::uuid, 'Congo'),  -- Leopard
    ('3a2017ac-7c87-5f7d-b97a-d752e978cc29'::uuid, 'Congo'),  -- Nathalys
    ('1be00af3-7907-50aa-b4d3-12cfd0404126'::uuid, 'Congo'),  -- Otoho d'Oyo
    ('4ededa3b-c372-5fbd-84d5-1c58b919cc50'::uuid, 'Congo'),  -- Pontenegrine
    ('4f9d7756-8d1b-54dc-887a-b464525c1feb'::uuid, 'Congo'),  -- RCB
    ('afb97756-3fd3-51b7-b10a-3509906d8038'::uuid, 'Congo'),  -- Red Stars
    ('a0ab2ecd-31c4-501a-98b8-ce29d2ed7f71'::uuid, 'Congo'),  -- V. Club Mokanda
    ('e9cb7c83-d777-5868-a056-4da7b3ca5aac'::uuid, 'Costa Rica'),  -- Club Sport Herediano
    ('799d2b91-0f97-57ef-90c2-4ed6eba5a157'::uuid, 'Costa Rica'),  -- Deportiva San Carlos
    ('60d70dcb-d9de-5c97-a1c2-f2852868289a'::uuid, 'Costa Rica'),  -- Deportivo Saprissa
    ('3b332255-c51f-5fc3-a5f8-531d4d8a1603'::uuid, 'Costa Rica'),  -- Escorpiones
    ('29b4add1-70c2-5095-88be-3542bdb5ffa5'::uuid, 'Costa Rica'),  -- Inter San Carlos
    ('d50ae2ee-bb90-5ed7-8afc-e0370e9a6a26'::uuid, 'Costa Rica'),  -- LD Alajuelense
    ('2f7eeb55-2ded-5c1c-a054-e15a7ec35f5a'::uuid, 'Costa Rica'),  -- Municipal Pérez Zeledón
    ('da7f6ce1-f12a-5d01-93fa-093d7fd845c4'::uuid, 'Costa Rica'),  -- Puntarenas FC
    ('422d7a62-55e2-54e6-a6bf-cc24c55a9210'::uuid, 'Costa Rica'),  -- Sporting FC
    ('a7f63142-902b-5378-a1f7-332c7b313383'::uuid, 'Croatia'),  -- Dinamo Zagreb
    ('9db065ef-bab2-5f8d-b762-826a271e5791'::uuid, 'Croatia'),  -- Hajduk Split
    ('037b6462-c460-53b1-9783-c6196ac0b117'::uuid, 'Croatia'),  -- HNK Gorica
    ('1402a6be-64a1-55cc-ad17-139bc52049e0'::uuid, 'Croatia'),  -- Istra 1961
    ('f47df184-e397-5798-aaca-445691f819d4'::uuid, 'Croatia'),  -- Lokomotiva Zagreb
    ('d2b16553-3ecb-5d0c-a6c8-337fb23f2326'::uuid, 'Croatia'),  -- NK Istra 1961
    ('fd264802-28a2-5145-84e5-7c95c2efca59'::uuid, 'Croatia'),  -- NK Lokomotiva
    ('72845699-ac11-5987-86c5-d6e59604cfe8'::uuid, 'Croatia'),  -- NK Varaždin
    ('13a9fea6-1368-5db2-9273-59ef25e4ebdc'::uuid, 'Croatia'),  -- Osijek
    ('253b816e-4b55-545c-9f78-6a6e02283805'::uuid, 'Croatia'),  -- Osijek
    ('6b152b2a-d3a7-5b92-847a-31c219aa4f06'::uuid, 'Croatia'),  -- Rijeka
    ('a501a358-2d38-56c0-9326-4dbc1f33fbc8'::uuid, 'Croatia'),  -- Rijeka
    ('b7a1039c-ba24-5f9e-92e3-bcfd6efa80c9'::uuid, 'Croatia'),  -- Rudeš
    ('d49339a5-c465-5329-8697-c9930dd5656b'::uuid, 'Croatia'),  -- Šibenik
    ('0002a18a-2541-5a62-80ef-cfb23a8f8685'::uuid, 'Croatia'),  -- Slaven
    ('3a176908-fa03-532e-8067-75644bfd2f67'::uuid, 'Croatia'),  -- Slaven Koprivnica
    ('0d0f3d4f-1806-5ed0-92ca-1603605ef10b'::uuid, 'Croatia'),  -- Varaždin
    ('c8d77141-491d-5792-bf80-7a88460f2a57'::uuid, 'Cyprus'),  -- AEK Larnaca
    ('bb1811dc-da57-50ab-a5d1-293fdc8600b1'::uuid, 'Cyprus'),  -- AEL Limassol
    ('026d888b-79cc-5825-a3d1-d952e113359e'::uuid, 'Cyprus'),  -- AEP Polemidion
    ('1e7f04fe-ffe0-5501-a405-02b5fec697cc'::uuid, 'Cyprus'),  -- Akritas Chlorakas
    ('68c8b96e-82ce-5f3c-b1b3-20cf29c55fca'::uuid, 'Cyprus'),  -- Anagennisi Deryneia
    ('c8616fc4-890a-51d2-aafa-45f075d45e15'::uuid, 'Cyprus'),  -- Anorthosis
    ('52749700-5d21-5aef-8534-fb0e050ff5cf'::uuid, 'Cyprus'),  -- APEA Akrotiri
    ('b21a867f-176b-5a1b-8a14-6580d8b01d97'::uuid, 'Cyprus'),  -- APOEL Nicosia
    ('c5c204d5-b439-5c65-939c-e97e94023ca1'::uuid, 'Cyprus'),  -- Apollon Limassol
    ('9291b1d2-809b-5e3c-a7ba-187249da3003'::uuid, 'Cyprus'),  -- Aris Limassol
    ('858ffecb-0520-550d-a59c-4791097106f9'::uuid, 'Cyprus'),  -- ASIL Lysi
    ('5d99bbfa-848e-513b-8e4e-a951008082d3'::uuid, 'Cyprus'),  -- Ayia Napa
    ('3d2c9362-348f-501e-af1c-10dbb56e03d0'::uuid, 'Cyprus'),  -- Chalkanoras Idaliou
    ('7c342a75-b2e1-5ed6-9dfe-bd359661960d'::uuid, 'Cyprus'),  -- Digenis Morphou
    ('059c37f9-8e0e-50ae-a2e0-db7a6ec72ef9'::uuid, 'Cyprus'),  -- Doxa Katokopia
    ('958d71f0-8949-5501-b468-532282069e14'::uuid, 'Cyprus'),  -- Enosis Paralimni
    ('0059e76f-21d3-5346-b54f-ce6ef9b6b10c'::uuid, 'Cyprus'),  -- Ermis Aradippou
    ('eda67e66-76d7-547a-a136-26945f75da71'::uuid, 'Cyprus'),  -- Ethnikos Achnas
    ('fe79dd2f-e08a-5633-8356-e743ba4334b9'::uuid, 'Cyprus'),  -- Iraklis Gerolakkou
    ('c0fc78ce-9310-5925-b357-e154237de533'::uuid, 'Cyprus'),  -- Karmiotissa
    ('e53e1a56-4e50-5314-a3f1-5e46e9074019'::uuid, 'Cyprus'),  -- Krasava Ypsonas FC
    ('7f725ca2-a4b1-5c65-8d56-37a526a80c9d'::uuid, 'Cyprus'),  -- MEAP Nisou
    ('cd4159cf-33a2-59a3-9f7e-51f32ff285ed'::uuid, 'Cyprus'),  -- Nea Salamis
    ('779fcb30-e8d5-58af-8e51-40fa0b70e43d'::uuid, 'Cyprus'),  -- Olympiakos Nicosia
    ('4f77db78-b2dc-5a4e-bd72-a452ffe212f6'::uuid, 'Cyprus'),  -- Omonia 29 Maiou
    ('5d767521-4a65-5cde-b84d-7672a115f054'::uuid, 'Cyprus'),  -- Omonia Aradippou
    ('9f358857-7b97-57ca-a02e-435dd7effeb7'::uuid, 'Cyprus'),  -- Omonia Nicosia
    ('4ca685a1-ccd5-5f18-acf9-a40c84d54ca5'::uuid, 'Cyprus'),  -- PAEEK
    ('772c5f5b-0c2d-5380-8ca2-3a3a3caa4c99'::uuid, 'Cyprus'),  -- Pafos FC
    ('d45919ae-c0a5-51e8-ac70-af41d6a7ec3c'::uuid, 'Cyprus'),  -- Spartakos Kitiou
    ('5a67b353-0a4d-51ad-afc2-94efca4b3745'::uuid, 'Czech Republic'),  -- Artis Brno
    ('8d9a7987-144d-5816-9838-3571c7a49015'::uuid, 'Czech Republic'),  -- Baník Ostrava
    ('31de957f-9201-539c-84c4-e2d37fdb91b4'::uuid, 'Czech Republic'),  -- Baník Ostrava B
    ('7bf1327d-c258-5997-a300-3ad8e6f50da2'::uuid, 'Czech Republic'),  -- Bohemians 1905
    ('aef511ef-fff9-5e15-9c41-ecb56f709f7f'::uuid, 'Czech Republic'),  -- Česká Lípa
    ('ac9a4f25-4d05-5d8f-b777-65a89d9531f3'::uuid, 'Czech Republic'),  -- Dukla Praha
    ('02bc4f6c-908f-540f-80fb-4210a8159b40'::uuid, 'Czech Republic'),  -- FC Silon Táborsko
    ('346a0ec5-19e3-53bb-83ec-44a11573f25d'::uuid, 'Czech Republic'),  -- FC Vlašim
    ('46bf0fc8-98ed-5303-a375-e7b9b26fb976'::uuid, 'Czech Republic'),  -- FC Zbrojovka Brno
    ('127e2fad-475a-5467-a60d-3b5adc9a1724'::uuid, 'Czech Republic'),  -- FC Zlín
    ('4b1bb298-e686-5336-96ab-6b9f0d04c6a5'::uuid, 'Czech Republic'),  -- Hanácká Slavia Kromeriz
    ('05c6c660-eb3d-5e7c-9fef-ef2381f77b27'::uuid, 'Czech Republic'),  -- Hradec Králové
    ('2390bd71-3044-5a63-af7c-8dcad2aad20f'::uuid, 'Czech Republic'),  -- Jablonec
    ('b2ca30aa-706d-5a1b-8772-758824a9b3f3'::uuid, 'Czech Republic'),  -- Jablonec
    ('7ab39fde-32e0-546b-af40-023e1eca684b'::uuid, 'Czech Republic'),  -- Karviná
    ('9319068a-fe35-56ea-a8fc-9aac57c764f6'::uuid, 'Czech Republic'),  -- Mladá Boleslav
    ('71f84849-176d-5ce5-b179-a695f00bd63f'::uuid, 'Czech Republic'),  -- Příbram
    ('6f243e1f-f2f5-52f9-b5f5-3324b9a05c4f'::uuid, 'Czech Republic'),  -- Sigma Olomouc
    ('de0deef5-b0b9-5df9-9cee-47b3e2e8224f'::uuid, 'Czech Republic'),  -- SK Prostějov
    ('11ba18eb-f874-5b58-b6dc-6e61a14ad13e'::uuid, 'Czech Republic'),  -- Slavia Prague
    ('3a74b077-2f28-5d61-887e-f1d8388b0d95'::uuid, 'Czech Republic'),  -- Slavia Prague
    ('63ab1dca-26e9-5cd9-998f-d1bcda2f6f71'::uuid, 'Czech Republic'),  -- Slavia Prague B
    ('50d01894-e489-5d24-8507-f3ed87612e42'::uuid, 'Czech Republic'),  -- Sparta Prague
    ('0e63ff1a-dbe6-579b-9378-229fbd44caef'::uuid, 'Czech Republic'),  -- Viktoria Plzeň
    ('975f7ff6-d282-5910-adde-d2a34b60159d'::uuid, 'Czech Republic'),  -- Vysočina Jihlava
    ('e2e7cffe-60ac-50b5-b998-b69ca6f86914'::uuid, 'Czech Republic'),  -- Žižkov
    ('391b1c13-6f56-50e0-9243-36428dd440f5'::uuid, 'Denmark'),  -- AaB
    ('839ad241-8de7-5e30-8a69-deb7a5fd6ce6'::uuid, 'Denmark'),  -- AaB
    ('7b70c33d-b7ec-5d9c-b403-1de99c75e22c'::uuid, 'Denmark'),  -- Aarhus Fremad
    ('a46d000e-ddd2-5648-8097-58257a10a17f'::uuid, 'Denmark'),  -- Aarhus Fremad
    ('93736d7d-a82e-55c7-9114-418b67dc0db7'::uuid, 'Denmark'),  -- AB
    ('ac9eab91-c4ca-55be-919c-a5720f48faca'::uuid, 'Denmark'),  -- AB
    ('9055c3a7-01ee-5fd1-9242-5f0997a72eae'::uuid, 'Denmark'),  -- AC Horsens
    ('e344a695-20b7-57ef-aeba-4925f1d274f2'::uuid, 'Denmark'),  -- AGF (W)
    ('651a8583-d2bf-5a67-a375-39b50542d47c'::uuid, 'Denmark'),  -- ASA Aarhus
    ('a1d4f174-b7a4-5481-8f00-86bb8da6f838'::uuid, 'Denmark'),  -- ASA Aarhus (W)
    ('2f071f6f-aa5d-5ecd-a646-a9d9a2559b13'::uuid, 'Denmark'),  -- B 93
    ('4301d5f2-fc93-5203-9238-66587e49044e'::uuid, 'Denmark'),  -- Brabrand
    ('a396d9fe-5321-505c-aab0-f0785eb1be22'::uuid, 'Denmark'),  -- Brondby
    ('5aec9015-c2d9-5c9d-b0e3-47d27e8f3e40'::uuid, 'Denmark'),  -- Brøndby IF (W)
    ('170b4cc1-8ef6-553c-a897-b71fe152d4e0'::uuid, 'Denmark'),  -- Brønshøj
    ('0df74686-0b72-51e1-ad87-16977f569d15'::uuid, 'Denmark'),  -- Esbjerg
    ('c31d08cd-8084-5616-86a8-a305b60c6732'::uuid, 'Denmark'),  -- Esbjerg fB
    ('4880743b-8788-5e18-9406-ec857d82b728'::uuid, 'Denmark'),  -- FA 2000
    ('170a51e7-103a-558d-a384-8fe915723619'::uuid, 'Denmark'),  -- FC Helsingør
    ('8808ac80-bb46-57ce-ad1a-f68bb1b55e2c'::uuid, 'Denmark'),  -- FC København
    ('65727477-c4f3-525d-b0ba-3d9229515944'::uuid, 'Denmark'),  -- FC København (W)
    ('45ba7454-b3c2-5a46-bb08-8ed967ef6d2d'::uuid, 'Denmark'),  -- FC Midtjylland
    ('da3b28ac-2ec5-5a40-866e-ed37bbc2e89d'::uuid, 'Denmark'),  -- FC Midtjylland (W)
    ('e2388ef1-4b99-547b-ab2d-ca317e6ed9ac'::uuid, 'Denmark'),  -- FC Nordsjælland (W)
    ('b4389d1c-8b27-5357-98b3-823131d3e673'::uuid, 'Denmark'),  -- FC Roskilde
    ('b35d2e56-954a-530b-999e-2609e856c5ab'::uuid, 'Denmark'),  -- Fortuna Hjørring (W)
    ('170f04b6-6442-54d8-82b5-f3efdd43d282'::uuid, 'Denmark'),  -- Fredericia
    ('27c0d0c4-2bef-589b-b1e4-0d70f3781925'::uuid, 'Denmark'),  -- Fredericia
    ('3ecbcd2c-cf89-5a80-a031-af545bc1a710'::uuid, 'Denmark'),  -- Frem
    ('d1490fad-7bc7-5949-a423-33ed2b7c1819'::uuid, 'Denmark'),  -- Fremad Amager
    ('248e5282-ca33-5b05-85b7-48df7a1430c7'::uuid, 'Denmark'),  -- HB Køge
    ('a19366fd-15e2-564f-a216-c3b857ffdbea'::uuid, 'Denmark'),  -- HB Køge
    ('ba58ee68-d801-58fa-af7b-b4b22142c3d0'::uuid, 'Denmark'),  -- HB Køge (W)
    ('7a46d3f2-2e00-5392-9d2e-dec463076525'::uuid, 'Denmark'),  -- HIK
    ('155e790f-d939-5c81-afcd-e4d12c6b3a0e'::uuid, 'Denmark'),  -- Hillerød
    ('a4870aee-5011-5f61-94b6-7826df8534c6'::uuid, 'Denmark'),  -- Hillerød
    ('ce96b902-f3d9-5a52-8485-e0bd9a86a0bb'::uuid, 'Denmark'),  -- Hobro
    ('fbca1236-1ecf-5d10-a8a5-92c596841237'::uuid, 'Denmark'),  -- Hobro
    ('a1351d58-25c6-5c8c-85f9-9989e0255a78'::uuid, 'Denmark'),  -- Holbæk B&I
    ('8668f48e-792e-5c32-894a-691da69d81a0'::uuid, 'Denmark'),  -- Holstebro Boldklub
    ('72800f2c-e4c3-549c-86b5-a1fbf3d2a1f8'::uuid, 'Denmark'),  -- Hørsholm Usserød IK
    ('813ff272-32fc-54a6-9a8c-2c6b8e7c4a23'::uuid, 'Denmark'),  -- Hvidovre
    ('c41b468c-051e-5e9e-851d-8080244414cd'::uuid, 'Denmark'),  -- Hvidovre
    ('4fb8f02b-0455-545b-98b0-eb4dc0e6793e'::uuid, 'Denmark'),  -- Ishøj IF
    ('09619d79-f70c-5c99-9443-545eebf6d6c3'::uuid, 'Denmark'),  -- Kolding
    ('ae8e5a31-c6a7-5dd6-a8c3-80fe271b8977'::uuid, 'Denmark'),  -- Kolding IF
    ('b1f2715f-f0fb-5bc7-b4df-c924f19992b0'::uuid, 'Denmark'),  -- Kolding IF (W)
    ('366d3abb-70a5-512a-8364-5846c03a8fd5'::uuid, 'Denmark'),  -- Lyngby
    ('787f6894-dc4a-54a2-ac13-4fb261407a54'::uuid, 'Denmark'),  -- Middelfart
    ('4ed21631-a248-572a-af07-3262edc49e59'::uuid, 'Denmark'),  -- Næsby
    ('a20e930f-9cf3-5358-812a-aefc6cddb43a'::uuid, 'Denmark'),  -- Næstved
    ('6b054de3-f8ab-5b1c-9c2b-d8c1463d9228'::uuid, 'Denmark'),  -- Nordsjælland
    ('80e02662-3f8d-5665-98d9-77426312cb37'::uuid, 'Denmark'),  -- Nordsjælland
    ('f329efde-6354-5a57-b7e7-e53941871c1b'::uuid, 'Denmark'),  -- Nykøbing FC
    ('130226f9-8f58-5e5e-8809-e657d2053d5a'::uuid, 'Denmark'),  -- OB
    ('ae787627-dd5a-5c13-b744-4cf457b0f4d1'::uuid, 'Denmark'),  -- OB
    ('ce584096-5136-520c-8005-f7316fa99d5b'::uuid, 'Denmark'),  -- OB Q (W)
    ('6a701f7c-0c01-5c1b-a99c-6b24da743e16'::uuid, 'Denmark'),  -- Randers FC
    ('a6cf0865-d4d7-5980-b042-6352d2589744'::uuid, 'Denmark'),  -- Ringsted
    ('c09a9a64-b293-51c4-b031-aaa6f5a43e26'::uuid, 'Denmark'),  -- Silkeborg
    ('bc20f106-a687-5e8f-91d6-f97f13f4926b'::uuid, 'Denmark'),  -- Skive
    ('c117d3b8-6fba-547f-8ea5-a38fa30ab59f'::uuid, 'Denmark'),  -- Sundby BK
    ('fd37422d-9d80-587a-baf5-82b2c83e2092'::uuid, 'Denmark'),  -- Thisted
    ('20ebc740-d40f-58ed-a2c8-1e38ea0ebd3d'::uuid, 'Denmark'),  -- Vanløse IF
    ('8120a638-79fe-5029-b863-eb74df462a9e'::uuid, 'Denmark'),  -- Vejle Boldklub
    ('f93e5d88-87a9-5e8a-b879-b33dd7fbd429'::uuid, 'Denmark'),  -- Vejle Boldklub
    ('823ae8b8-1696-5b47-9bfd-958ca72b7e9f'::uuid, 'Denmark'),  -- Vendsyssel
    ('7b1c9271-92fd-534c-9383-956eb54e4943'::uuid, 'Denmark'),  -- Vendsyssel FF
    ('7a19fb35-7929-5f46-b500-02bdd48bce24'::uuid, 'Denmark'),  -- Viborg
    ('802d7f94-e18f-58e7-9048-2516a8a6e4c8'::uuid, 'Denmark'),  -- VSK Aarhus
    ('8a73fa0e-1511-5ba4-9d84-fb6079ab6741'::uuid, 'Ecuador'),  -- Aucas
    ('dfb59dfd-0a15-5395-a8ec-e033d0c69e66'::uuid, 'Ecuador'),  -- Aucas
    ('b72bf694-baa7-53a5-a390-90a02b1c88f5'::uuid, 'Ecuador'),  -- Barcelona
    ('c5514880-3511-5244-8343-4fe9b895eaa6'::uuid, 'Ecuador'),  -- Barcelona SC
    ('7dc3c4de-cfd8-57fa-8894-c48e022143c3'::uuid, 'Ecuador'),  -- CSD Macará
    ('a92a2bdb-bc9f-5a0b-9fde-38ab821a1734'::uuid, 'Ecuador'),  -- Delfín
    ('e384a90b-eaaf-511e-94d1-abaf0e81904d'::uuid, 'Ecuador'),  -- Delfín
    ('35364d4f-9aeb-5f38-b0d1-4729495b44f1'::uuid, 'Ecuador'),  -- Deportivo Cuenca
    ('da23305b-7126-55ff-b897-d8958a9c3b2d'::uuid, 'Ecuador'),  -- Deportivo Cuenca
    ('60d0480c-17d8-53e2-8598-a81666b949bf'::uuid, 'Ecuador'),  -- Emelec
    ('d4e796ca-5670-5bfb-ac8a-8d2c1fe2411b'::uuid, 'Ecuador'),  -- Emelec
    ('58e55ea8-77b7-5a0e-bc92-e0dbd4a6d186'::uuid, 'Ecuador'),  -- Guayaquil City
    ('62ab3cfa-400a-5379-99bd-4dfb2a337b62'::uuid, 'Ecuador'),  -- Guayaquil City
    ('25a6925c-a0c8-509e-b0c5-2f978bec3aaa'::uuid, 'Ecuador'),  -- Independiente del Valle
    ('0a1e1664-49f0-5808-a8fa-86d3bd3d3a36'::uuid, 'Ecuador'),  -- Independiente Valle
    ('d25e7704-b703-54cc-90ec-996b396acf8e'::uuid, 'Ecuador'),  -- LDU de Quito
    ('5eeef1fd-0edf-59ee-b700-b3eb7e1e11e8'::uuid, 'Ecuador'),  -- LDU Quito
    ('7e49c3ae-2e03-5598-8316-a37b8a8ed209'::uuid, 'Ecuador'),  -- Leones
    ('46d709d1-276a-51dc-80da-b1ff7a320f0a'::uuid, 'Ecuador'),  -- Leones del Norte
    ('2a416507-87bc-5536-aa16-c1e73178bb98'::uuid, 'Ecuador'),  -- Libertad
    ('7e266912-6fff-587e-88a4-28eab49b5b8c'::uuid, 'Ecuador'),  -- Libertad
    ('63752e80-4137-5e77-ae01-ff71f9e7ad84'::uuid, 'Ecuador'),  -- Macará
    ('2b03bf34-e3d5-55a4-bb13-aa1c57648a74'::uuid, 'Ecuador'),  -- Manta
    ('c294e54c-3e1b-5069-9880-57ec41ab2888'::uuid, 'Ecuador'),  -- Manta
    ('5ee4d4d7-9bb5-5aac-9d3a-f365197f5420'::uuid, 'Ecuador'),  -- Mushuc Runa
    ('87173ec7-bced-5402-817c-caeabc07776e'::uuid, 'Ecuador'),  -- Mushuc Runa
    ('0ff53e90-d319-5494-b5a1-4894b22a31a5'::uuid, 'Ecuador'),  -- Orense
    ('b6eb7791-afc8-5b88-82d2-205384228aef'::uuid, 'Ecuador'),  -- Orense
    ('51c733a7-b854-5717-89f7-8a3dd10507a1'::uuid, 'Ecuador'),  -- Técnico Universitario
    ('ecdce5a7-601a-50dd-b812-ba60341075a6'::uuid, 'Ecuador'),  -- Técnico Universitario
    ('442b236c-ae72-517f-a9db-ac266e6619b6'::uuid, 'Ecuador'),  -- Universidad Católica
    ('49c25e49-d2fa-5dcd-b673-2dbcbe062284'::uuid, 'Ecuador'),  -- Universidad Católica
    ('631fd99b-d200-52f9-af66-88cc4b1b69ce'::uuid, 'Egypt'),  -- Abo Qir Semad
    ('0c6d340e-81b9-5451-97c1-5877a4d27c89'::uuid, 'Egypt'),  -- Abu Qir Semad
    ('4aa2f507-bb58-54f7-baa7-385cef82337e'::uuid, 'Egypt'),  -- Al Ittihad Alexandria
    ('93bd6382-4c2c-53ea-a71f-6f0c1f079484'::uuid, 'Egypt'),  -- Al Ittihad Alexandria
    ('0cddd6e7-2e4b-511a-b382-4d4a819b8d4c'::uuid, 'Egypt'),  -- Arab Contractors
    ('3bffcccb-8dd6-50ed-abec-8b24c5285dab'::uuid, 'Egypt'),  -- Asyut Petroleum
    ('826c96a2-372b-5aa2-8a65-9efd61b0515a'::uuid, 'Egypt'),  -- Asyut Petroleum
    ('a4276a49-7a77-519f-814d-d6dee0d6fcd5'::uuid, 'Egypt'),  -- El Gouna FC
    ('e135db6c-0c86-5151-b60a-73e7aecb5548'::uuid, 'Egypt'),  -- El Gouna FC
    ('669b512e-e3df-5eab-80d0-1da5d7fb344a'::uuid, 'Egypt'),  -- National Bank
    ('72b682a8-9c5e-5c89-9c6e-9d3b2bd78031'::uuid, 'Egypt'),  -- National Bank
    ('12afbc08-6877-53dd-9530-569ae8623e91'::uuid, 'Egypt'),  -- Petrojet-Suez
    ('7d25a5ce-3c5b-5234-bb29-45aa72fd78af'::uuid, 'Egypt'),  -- Petrojet-Suez
    ('8eb7ad0f-4b9b-5c64-ac9c-1036261ac5d1'::uuid, 'Egypt'),  -- Pyramids
    ('9c077af3-404e-52d8-b7fe-9bab966d2db8'::uuid, 'Egypt'),  -- Tala'ea El Gaish
    ('e4be41fa-53f7-5af4-ae0f-1ca37f088f7d'::uuid, 'Egypt'),  -- Tala'ea El Gaish
    ('288df460-49c2-55fa-87ab-562f05620f30'::uuid, 'Egypt'),  -- Wadi Degla FC
    ('7ba8920e-e750-5f21-920e-40dd5922ab6a'::uuid, 'Egypt'),  -- Wadi Degla FC
    ('14701719-5ba1-5115-80a8-ed1999b8837f'::uuid, 'El Salvador'),  -- Alianza FC
    ('b486b6cf-6f7f-5cab-8df3-8af344fcd8f2'::uuid, 'El Salvador'),  -- Atletico Balboa
    ('e7e8537f-de3b-5144-87cf-9b79d2f8687a'::uuid, 'El Salvador'),  -- CD Águila
    ('73aa56a3-fd0e-5c5c-935f-1e9b77d39308'::uuid, 'El Salvador'),  -- CD Cacahuatique
    ('67874e12-9265-5fdf-a031-10f0bffe61ef'::uuid, 'El Salvador'),  -- CD FAS
    ('3cb31cc7-5f9a-56f6-a02f-3473b3bd4d92'::uuid, 'El Salvador'),  -- CD Platense Municipal
    ('4864712d-8458-57b7-a969-5aea24ed7321'::uuid, 'El Salvador'),  -- Firpo
    ('1359a8e8-523d-50c7-ab2a-6b7d0cc65b0e'::uuid, 'El Salvador'),  -- Fuerte San Francisco
    ('d94a17ef-c085-5f75-b21e-1a2885376ac0'::uuid, 'El Salvador'),  -- Inca Aruba
    ('e06e311d-646c-5445-a3bf-2c1c72bcc0a3'::uuid, 'El Salvador'),  -- Inter Santa Tecla
    ('ad935138-53e6-537a-a8e8-118ffc6d5a80'::uuid, 'El Salvador'),  -- Isidro Metapan
    ('95ec56e8-777a-5a3e-b095-1b8b130ca330'::uuid, 'El Salvador'),  -- Municipal Limeno
    ('8c97dbc5-e051-5318-b101-2da918aabd4f'::uuid, 'England'),  -- Accrington Stanley
    ('9674b485-933a-5c05-a747-07f117b2c549'::uuid, 'England'),  -- Accrington Stanley
    ('165939f2-0c03-5da3-b0a2-12c62fe08b40'::uuid, 'England'),  -- AFC Bournemouth
    ('4818195b-b19c-5efc-a54f-95f7d6d7135a'::uuid, 'England'),  -- AFC Bournemouth
    ('bf05cb0b-7533-55f1-88d4-ba8da205235a'::uuid, 'England'),  -- AFC Bournemouth
    ('f2697491-bcda-53a5-be90-bab6fcce73c8'::uuid, 'England'),  -- AFC Fylde
    ('edb209cf-555a-5dc3-802b-35c3c82e8d7b'::uuid, 'England'),  -- AFC Totton
    ('dbde8477-eca3-5aaf-991b-888cc84d843d'::uuid, 'England'),  -- AFC Wimbledon
    ('04d85eb7-5333-5abc-8537-a2272a21bf1a'::uuid, 'England'),  -- Aldershot
    ('49220eb0-9d46-517b-8043-87af0633377b'::uuid, 'England'),  -- Aldershot Town
    ('91f3c55b-8391-59b7-94e7-3f84af5342fc'::uuid, 'England'),  -- Alfreton Town
    ('57274fb4-7224-54bf-a523-59035fa21738'::uuid, 'England'),  -- Altrincham
    ('fb11ac0d-b926-595c-bfee-b8e314be3773'::uuid, 'England'),  -- Alvechurch
    ('567e18ba-ca17-53bc-b8b8-b763183c62dc'::uuid, 'England'),  -- Anstey Nomads
    ('3994bc63-de83-5d92-8de1-b6fb0dc7ecc9'::uuid, 'England'),  -- Arsenal
    ('46c35d45-84b4-5199-9cd9-214e479ef5e8'::uuid, 'England'),  -- Arsenal
    ('07a0ee85-cb6a-5b0a-881f-8abbd28c5c24'::uuid, 'England'),  -- Arsenal U21
    ('66dd1276-c938-5417-8fd2-5909853e053e'::uuid, 'England'),  -- Arsenal (W)
    ('ec322476-9a07-5d9d-924c-a48dddd32e2a'::uuid, 'England'),  -- Ashton United
    ('1f3620ba-86eb-5e01-a7ee-5153acb6bb7c'::uuid, 'England'),  -- Aston Villa
    ('cadea9a8-a605-5123-8919-f7bca71ff2f7'::uuid, 'England'),  -- Aston Villa
    ('582b9d30-5719-5368-aa08-8dd33c16923d'::uuid, 'England'),  -- Aston Villa U21
    ('02d9bcdc-a5d5-5872-8826-b862c682ee82'::uuid, 'England'),  -- Aston Villa (W)
    ('28aa4088-70bf-5d72-b421-d5c418b2886e'::uuid, 'England'),  -- Avro
    ('326263d9-85de-5b4b-baaf-cc8fe96f1e3f'::uuid, 'England'),  -- Bamber Bridge
    ('858091bd-a020-5287-9e50-b1e7d41c06fb'::uuid, 'England'),  -- Banbury United
    ('74df55cf-8ae1-5f4a-a8d7-c80f599f14ef'::uuid, 'England'),  -- Barnet
    ('a26d9dd2-79ec-5fa3-b404-2fa1b96653fc'::uuid, 'England'),  -- Barnet
    ('afa32c4b-009e-5aa6-8ede-c85ade3b0ff8'::uuid, 'England'),  -- Barnsley
    ('90312dcf-4dd0-5496-9997-6186b13ee58c'::uuid, 'England'),  -- Barrow
    ('67861c48-d4a5-50e9-806a-68edfe956d5c'::uuid, 'England'),  -- Basingstoke
    ('159f42d5-148c-5d81-8132-a6bfd36633f8'::uuid, 'England'),  -- Bath City
    ('f6cd9a16-2823-5002-b224-4665db960ca9'::uuid, 'England'),  -- Berkhamsted
    ('a48195b4-6105-57df-a2ce-996e7990ac5d'::uuid, 'England'),  -- Billericay
    ('ff46eb52-7511-5a95-bfb6-e8b7f77d217c'::uuid, 'England'),  -- Birmingham
    ('6fc543b4-ee5d-585e-87b7-d89ad2bc654c'::uuid, 'England'),  -- Birmingham City
    ('cae31d54-bdb9-5222-affa-092d38103901'::uuid, 'England'),  -- Birmingham City
    ('917f9c58-687f-5210-9289-98f6e8763a90'::uuid, 'England'),  -- Birmingham U21
    ('c72681b5-cfbd-57b7-8dba-081fdd977016'::uuid, 'England'),  -- Bishop's Stortford
    ('3b831e8a-5dce-5413-888c-cc5e80eed9c8'::uuid, 'England'),  -- Blackburn Rovers
    ('dd9a48df-c934-567e-a911-0da50f0ad218'::uuid, 'England'),  -- Blackburn Rovers
    ('1c1ac690-a223-5e25-8e74-42048e1aa795'::uuid, 'England'),  -- Blackburn Rovers U21
    ('09314a14-1413-5e1b-959c-79ed43be0389'::uuid, 'England'),  -- Blackpool
    ('3d85a452-2981-569b-ae59-9e950aa244f1'::uuid, 'England'),  -- Bolton Wanderers
    ('f764f4f8-3b58-57d4-9d09-3689c234c194'::uuid, 'England'),  -- Bolton Wanderers
    ('5ed85fe9-62fa-5313-82c1-21971bd30568'::uuid, 'England'),  -- Boston United
    ('fb02fd21-598b-53fd-b8ef-6aa35fbcf755'::uuid, 'England'),  -- Bournemouth U21
    ('8f13611b-c2c3-51ed-9449-b364a09d768c'::uuid, 'England'),  -- Bracknell Town
    ('7abfdcb6-9cb3-5b59-9e4c-055b69ed05f0'::uuid, 'England'),  -- Bradford City
    ('d330b12e-d8b9-5bc8-a7fd-53454b9f0a52'::uuid, 'England'),  -- Bradford City
    ('6a590574-cc88-5f9c-bbd8-a703dfe6cc14'::uuid, 'England'),  -- Braintree Town
    ('2d26fef5-c049-5c7b-bc47-30d12ff5d2cc'::uuid, 'England'),  -- Brentford
    ('4ad06673-9f52-53cb-87dd-406676d6d814'::uuid, 'England'),  -- Brentford FC
    ('ee74f4fa-d6f4-593d-a880-0dc170bf322a'::uuid, 'England'),  -- Brentford U21
    ('94aa016c-4df5-5ed3-ad5e-2230cb38922d'::uuid, 'England'),  -- Brentwood
    ('1d985375-9181-56a3-8a58-8b892981c9f7'::uuid, 'England'),  -- Brighton & Hove Albion
    ('0b082282-4cd2-5948-a41f-48daa95a82e9'::uuid, 'England'),  -- Brighton (W)
    ('55a8d958-3880-533d-92a4-2ced35e984f6'::uuid, 'England'),  -- Bristol City
    ('e8175fd5-31c8-5ce0-8970-9defe69d8987'::uuid, 'England'),  -- Bristol City
    ('2ad95dec-02e3-52ec-a9ec-2f155d816e5d'::uuid, 'England'),  -- Bristol City (W)
    ('a0ef7f05-4323-57bc-96a3-b2ac2d504bb9'::uuid, 'England'),  -- Bristol Rovers
    ('fdd3740c-0551-5539-bf95-093ab70bbe1f'::uuid, 'England'),  -- Bristol Rovers
    ('e0ea3718-29a8-5ce1-ab09-bb7de5975059'::uuid, 'England'),  -- Bromley
    ('e8963a6c-b2f5-5eac-8909-0ac9fcc4b52c'::uuid, 'England'),  -- Bromley
    ('d2ebf4f3-00bb-567f-a968-400879319d30'::uuid, 'England'),  -- Bromsgrove Sporting
    ('c1b78171-71ff-5710-bf42-ede95645a9dd'::uuid, 'England'),  -- Burnley
    ('d31d8e57-8ce3-571e-b6a1-376bc1d8b6f7'::uuid, 'England'),  -- Burnley FC
    ('c37bb89d-60a4-51f2-b90d-5b0b85474c1f'::uuid, 'England'),  -- Burnley FC Women (W)
    ('0807601f-227b-550e-90aa-455c3b04c667'::uuid, 'England'),  -- Burton Albion
    ('efc522ef-d69b-50b5-b6f5-02f7ed6c784c'::uuid, 'England'),  -- Burton Albion
    ('afb3adec-3ee4-5c46-a96e-c3b12560ad6b'::uuid, 'England'),  -- Bury
    ('9d434849-1bdc-50ef-8ed2-aa45a0e1cd31'::uuid, 'England'),  -- Bury Town
    ('7d6a64e9-f142-5953-bc05-8530b3aa63bc'::uuid, 'England'),  -- Cambridge United
    ('42d54065-0ac5-5b60-82b5-43b0c131ac60'::uuid, 'Wales'),  -- Cardiff City
    ('d23dfaa0-fc3e-5615-badd-0d1cd77ea23d'::uuid, 'Wales'),  -- Cardiff City
    ('38318314-e1ee-5509-976c-15a11c063920'::uuid, 'England'),  -- Carlisle United
    ('2b0afc30-6a9d-54fd-86ce-f0fe856819e7'::uuid, 'England'),  -- Charlton Athletic
    ('b1fcaa62-6e44-561d-9ee2-f9aa26df593b'::uuid, 'England'),  -- Charlton Athletic
    ('5bcfc3b5-b938-5a6a-8003-502eb51065a4'::uuid, 'England'),  -- Charlton (W)
    ('aa282d2b-eb7b-58f7-8fef-0f1ee8715020'::uuid, 'England'),  -- Chelmsford
    ('cf785ca4-62b6-53e5-a702-e2b4343b9ca5'::uuid, 'England'),  -- Chelsea
    ('134f3859-ffa2-560c-b94f-ff8540824ca1'::uuid, 'England'),  -- Chelsea U21
    ('1222bc05-646c-5bed-9a2a-e532bebc5d15'::uuid, 'England'),  -- Chelsea (W)
    ('0bc7b5ce-7df1-50ce-b6c7-f54df7ab153e'::uuid, 'England'),  -- Cheltenham Town
    ('2c8fbfd4-7b4e-5ea4-ac99-d1b1058a400a'::uuid, 'England'),  -- Cheltenham Town
    ('9329493a-5410-50f4-b80c-6eebf490717f'::uuid, 'England'),  -- Chertsey Town
    ('96e2296e-c555-588c-9a8c-54c46f89635a'::uuid, 'England'),  -- Chesham United
    ('8272d142-9f5e-58c7-88aa-8eb51a7ffab5'::uuid, 'England'),  -- Chesterfield
    ('91a4a937-70fe-58e7-b99c-de3556655851'::uuid, 'England'),  -- Chesterfield
    ('e2635855-90c8-56a8-af61-86ceae9e340a'::uuid, 'England'),  -- Chichester City FC
    ('9f105d8b-89a0-52ce-9e8a-364caa4db1a3'::uuid, 'England'),  -- Chippenham Town
    ('6f33ca4f-36be-52d4-9eaf-7d5d7632327f'::uuid, 'England'),  -- Cleethorpes Town
    ('1224b9ed-b7af-5082-a0aa-1bdea64d1e74'::uuid, 'England'),  -- Colchester United
    ('6c3b299e-f137-5a5d-bd24-4c6dd387677a'::uuid, 'England'),  -- Colchester United
    ('886d4ba5-2d2e-50cf-933f-022a7c30196f'::uuid, 'England'),  -- Coventry
    ('46eef478-83c8-5d38-91c7-e5e0d61f61f7'::uuid, 'England'),  -- Coventry City
    ('9875ff12-ddf1-57c3-b391-3db13841aa7c'::uuid, 'England'),  -- Crawley Town
    ('e388d74f-69cd-57b8-bebd-2ed7fe7135c6'::uuid, 'England'),  -- Crawley Town
    ('8c739615-094b-5485-b4a9-7540b2e5d64e'::uuid, 'England'),  -- Crewe Alexandra
    ('e021c19a-c845-5e47-bf52-f1f316fd7277'::uuid, 'England'),  -- Crewe Alexandra
    ('34389866-3ce1-5cb8-a3cd-9af540676bb1'::uuid, 'England'),  -- Crystal Palace
    ('3dc61701-cea6-5aa0-ab5f-368636be9896'::uuid, 'England'),  -- Crystal Palace
    ('2b0f8340-f6f2-5e42-9036-5942d4b8409e'::uuid, 'England'),  -- Crystal Palace U21
    ('1cfd10ca-c4f2-55b0-999b-93e38f8c3502'::uuid, 'England'),  -- Crystal Palace (W)
    ('1b78fe05-7a45-564d-a0d8-965750d36f25'::uuid, 'England'),  -- Curzon
    ('1ed4ea70-b00c-5508-af72-e40397188d7c'::uuid, 'England'),  -- Dagenham & Redbridge
    ('5d96a79d-ab6a-5eb3-9fc9-288cc65aca54'::uuid, 'England'),  -- Darlington
    ('fe3d88a5-d5e5-586e-933d-88b7e4a2134f'::uuid, 'England'),  -- Derby County
    ('6ab85f67-228b-50a9-a6a3-6c8b511ebeea'::uuid, 'England'),  -- Derby County U21
    ('3b5b82b0-4846-5ab0-a71b-5a40c222add3'::uuid, 'England'),  -- Doncaster Rovers
    ('8d4a1b6d-642e-500f-8e0b-6bf61242b60a'::uuid, 'England'),  -- Doncaster Rovers
    ('9822f68c-a75d-5eb4-bf66-120577e39bca'::uuid, 'England'),  -- Dorking Wanderers
    ('130e144d-88ce-5362-9720-bd32c147fe7b'::uuid, 'England'),  -- Dover
    ('f3c818a6-a2a0-5f98-81b3-3dc41dd3793b'::uuid, 'England'),  -- Durham W
    ('2820d15f-5f06-5449-b855-74d071eb786a'::uuid, 'England'),  -- Durham Women FC (W)
    ('1e5d9c68-0a59-5647-964a-2b0367ffe687'::uuid, 'England'),  -- Ebbsfleet United
    ('d261a5ea-46e6-512b-b95c-a44964ad7a69'::uuid, 'England'),  -- Emley
    ('4f8854d8-8bc7-5bfb-9c91-ed5ef0ac3d30'::uuid, 'England'),  -- Everton
    ('b116a484-32eb-5c48-bbaf-5525cb16d06a'::uuid, 'England'),  -- Everton
    ('38f8f088-1efa-5d7a-a1ee-cf74c4341557'::uuid, 'England'),  -- Everton U21
    ('2711b46d-5fe6-54a1-9961-05a2c8cc410c'::uuid, 'England'),  -- Evesham United
    ('50fe6034-2624-59ee-b84f-253be027f14d'::uuid, 'England'),  -- Exeter City
    ('6e66381e-af84-5b97-84fc-b3eaa6c17fa9'::uuid, 'England'),  -- Exeter City
    ('f3e05b5e-54d4-54e4-b2b4-acb8633648e1'::uuid, 'England'),  -- Farnborough
    ('9a74d278-de44-5b95-8736-e4a1035295c3'::uuid, 'England'),  -- Farnham Town
    ('282cec3f-a012-5a8a-9b2f-100ecdb19b44'::uuid, 'England'),  -- FC Halifax
    ('a0e4ee8f-e7ea-5519-b996-5fe7e91eb5b8'::uuid, 'England'),  -- FC United of Manchester
    ('89e8ea36-458e-5b57-b948-58b384f4575e'::uuid, 'England'),  -- Fleetwood Town
    ('efc92bdc-425c-51ce-b9b7-37ed2a8bcf29'::uuid, 'England'),  -- Fleetwood Town
    ('cfd0aad8-e2a8-5751-a3ab-0f02d14f2c1a'::uuid, 'England'),  -- Folkestone Invicta
    ('69016715-c976-518e-9142-382b5b5ac273'::uuid, 'England'),  -- Forest Green Rovers
    ('860b9d7f-eebb-5520-949b-abb2a2cd8e07'::uuid, 'England'),  -- Frome Town
    ('a7450d57-804e-544a-bf23-0fa0c15b8989'::uuid, 'England'),  -- Fulham
    ('c122ebf6-b289-5d41-ac04-6fdc572b80f1'::uuid, 'England'),  -- Fulham U21
    ('18d96d56-5a84-5489-9e3d-c3c6d3a25c05'::uuid, 'England'),  -- Gainsborough
    ('093b1120-a4d9-56b8-974b-61758faf37cc'::uuid, 'England'),  -- Gillingham
    ('4c810d2d-bdaa-5327-98ce-eea4e7c6db69'::uuid, 'England'),  -- Gillingham
    ('56d3f033-8696-5524-940f-42f8e0e84174'::uuid, 'England'),  -- Gloucester City
    ('6c1013ef-26ed-5985-b564-dc3f8458262c'::uuid, 'England'),  -- Gosport Borough
    ('1788257c-b138-5881-9a4b-efcb362cd283'::uuid, 'England'),  -- Grimsby Town
    ('8094e538-8025-5488-8a91-a5d1039855b5'::uuid, 'England'),  -- Grimsby Town
    ('1ce78fd9-5af4-5372-a8f1-d4832033b7eb'::uuid, 'England'),  -- Guiseley
    ('7814ee50-5b93-5c36-94ef-466c4d2efa16'::uuid, 'England'),  -- Halesowen Town FC
    ('95ccd594-7b88-5924-8a99-d5b71ec6afc9'::uuid, 'England'),  -- Hampton & Richmond
    ('945eee23-9cbe-5404-86cd-74bf9ac661d5'::uuid, 'England'),  -- Hanwell Town
    ('2956ef71-3f6d-5a08-abb6-ed0433c0d3ab'::uuid, 'England'),  -- Hanworth Villa
    ('0c7b0a27-ac80-5b09-aa89-419b9ac7fa63'::uuid, 'England'),  -- Hartlepool United
    ('f6c227a4-b845-5f72-b5fe-6a3d3aa54641'::uuid, 'England'),  -- Hednesford
    ('cec9b224-12ee-554d-9d07-4bfdd193b7eb'::uuid, 'England'),  -- Hemel Hempstead
    ('e1e83972-efaf-5e96-aee6-2b7555116b96'::uuid, 'England'),  -- Hereford
    ('57f3bae3-5433-5f8b-a428-209006ce2cf3'::uuid, 'England'),  -- Hitchin Town
    ('59d8da1a-d3a3-55b9-b7fb-4577dd8dce11'::uuid, 'England'),  -- Horsham
    ('71a58a09-0384-5707-8150-394dcad91fb1'::uuid, 'England'),  -- Huddersfield Town
    ('e91e27c9-a1f8-5d90-9610-4f1f6acfa791'::uuid, 'England'),  -- Huddersfield Town
    ('4a151ffd-7ab0-53c9-9617-64ce01dc5759'::uuid, 'England'),  -- Hull
    ('f7973aad-5ca8-5c2d-a252-05cf91212adc'::uuid, 'England'),  -- Hull City
    ('983c9a0d-80cf-5cfb-8976-93bc0465ffe7'::uuid, 'England'),  -- Hyde United
    ('0a8d58e5-4385-52db-9c86-2946c0f36376'::uuid, 'England'),  -- Ilkeston Town
    ('ae095320-688f-5870-a208-fa9d6604ff70'::uuid, 'England'),  -- Ipswich
    ('423b9847-42d5-5f1f-b6b1-f316ec1998e4'::uuid, 'England'),  -- Ipswich Town
    ('4db59b4d-a648-5cf8-91c5-9b709d6c7dfe'::uuid, 'England'),  -- Ipswich Town U21
    ('a57d964d-6cba-535a-8211-e766345296f6'::uuid, 'England'),  -- Ipswich Town WFC (W)
    ('216f0a22-17e8-515d-8656-bfc94cd9f2de'::uuid, 'England'),  -- Kettering Town FC
    ('d724cc0f-852a-53cc-9f5e-ec8ab620ad5d'::uuid, 'England'),  -- Lancaster City
    ('1acbfa71-f952-54c7-8b71-05b1d6c7689e'::uuid, 'England'),  -- Leamington
    ('5fcea7cd-0255-50ed-962a-1a3a6beb4450'::uuid, 'England'),  -- Leeds United
    ('576470e7-3c8f-5c7d-a884-9efe03dc3fd4'::uuid, 'England'),  -- Leek Town
    ('096d6361-482d-5626-8c09-3b2ebb15b410'::uuid, 'England'),  -- Leicester City
    ('8f823878-7756-51db-89b4-2fb151398131'::uuid, 'England'),  -- Leicester City
    ('39f83601-2ec7-5ad3-ac9d-5923ceeab5f7'::uuid, 'England'),  -- Leicester City U21
    ('69899c68-d8d8-5e3f-af03-39e9ab01c4c4'::uuid, 'England'),  -- Leighton Town
    ('2dbe6812-9c8c-5dc1-a715-cf4743dc9392'::uuid, 'England'),  -- Leiston
    ('802e16df-5ada-5926-92f5-abbca250a44c'::uuid, 'England'),  -- Leyton Orient
    ('b94afe25-d19e-5227-ad80-036b38e6e047'::uuid, 'England'),  -- Leyton Orient
    ('4d324e83-215e-5570-a18e-c068873e6d45'::uuid, 'England'),  -- Lincoln City
    ('afa6c9c9-ca2b-524c-bf51-bd10de75b1bc'::uuid, 'England'),  -- Lincoln City
    ('4d3566c0-6c92-5ebc-8f89-61a481a3b1e2'::uuid, 'England'),  -- Liverpool
    ('55db5253-9b4c-542b-b403-6e2cdc661548'::uuid, 'England'),  -- Liverpool
    ('a46f30f5-0c7a-5d08-955e-6cbad678aebc'::uuid, 'England'),  -- Liverpool (W)
    ('42a839c9-7ebf-5eb7-99ea-7ab71806b037'::uuid, 'England'),  -- Luton Town
    ('aed0b968-4d8e-5487-a805-5f1c176de4ed'::uuid, 'England'),  -- Luton Town
    ('ff15410e-bc43-5954-be12-83a65b86c6c5'::uuid, 'England'),  -- Maidenhead United
    ('9a7cbae2-81d1-5f3f-b7f5-950ef9e3d37e'::uuid, 'England'),  -- Maidstone United
    ('65a5e08f-118b-510f-994c-906434dfc94b'::uuid, 'England'),  -- Malvern Town
    ('213d9f01-9ab7-5ee8-9cb2-7dd9e8ad7ec9'::uuid, 'England'),  -- Manchester City
    ('f7d2a7c2-1bac-5c88-bbf4-4565892d2828'::uuid, 'England'),  -- Manchester City
    ('7594d3ff-b03c-572c-8bb7-e803b8057a8c'::uuid, 'England'),  -- Manchester City U21
    ('18cf60d5-6675-5851-b505-1af1b98fc5e6'::uuid, 'England'),  -- Manchester United
    ('6e65004b-991c-5003-a3f3-8e29d1f875bf'::uuid, 'England'),  -- Manchester United
    ('7ca9045f-ada3-534b-a62c-9d50119d7a68'::uuid, 'England'),  -- Manchester United (W)
    ('357ec29d-aec0-5188-8de8-4cafd0070688'::uuid, 'England'),  -- Manchester Utd U21
    ('b0d4431f-f7c3-5bd8-977d-19127bd61874'::uuid, 'England'),  -- Mansfield Town
    ('ed88c07e-98cc-5852-81ee-02949e883eb2'::uuid, 'England'),  -- Mansfield Town
    ('6491aecc-c54a-5c3c-92b6-4a17369d3024'::uuid, 'Wales'),  -- Merthyr Town
    ('0b2f6d78-ecf0-5c74-a51b-8cd33341bfc8'::uuid, 'England'),  -- Middlesbrough
    ('74897084-42f1-56a8-94c8-dfaa9e46ebc5'::uuid, 'England'),  -- Middlesbrough
    ('538f15df-2d18-5654-a863-e4e5ad33fc96'::uuid, 'England'),  -- Middlesbrough U21
    ('48effb07-2b9f-5d4c-a6d6-e95ea4ff88d9'::uuid, 'England'),  -- Millwall
    ('cce87e9f-4c7b-5791-aa97-2240aa69999b'::uuid, 'England'),  -- Milton Keynes Dons
    ('24dc2157-5255-5cc8-a602-62b24543dd94'::uuid, 'England'),  -- Needham Market
    ('2e253e44-5353-5a37-ba0c-f137e40c926e'::uuid, 'England'),  -- Newcastle United
    ('5e70bfb0-0843-5a5a-8322-ca537416a0b0'::uuid, 'England'),  -- Newcastle United
    ('0f5d4355-68c5-5088-8062-e23015065709'::uuid, 'England'),  -- Newcastle United U21
    ('bd44cee5-3813-5640-997b-9570e06bb328'::uuid, 'England'),  -- Newcastle United (W)
    ('6a97f431-bc40-52b8-81ad-3261470cc2d8'::uuid, 'England'),  -- Newcastle Utd W
    ('79afc29a-baf7-5e77-ab11-5b6ae1b3ed91'::uuid, 'Wales'),  -- Newport
    ('e90a61fe-e5a6-556d-92ca-3fe4faa0be28'::uuid, 'Wales'),  -- Newport County
    ('f1704ff6-71a8-55de-91ee-b04806c57c3f'::uuid, 'Wales'),  -- Newport County
    ('807eff82-e4a1-5217-920f-3098e9f8e74e'::uuid, 'England'),  -- Northampton Town
    ('9ede3cb0-e45c-5d80-9afe-5cbe2b9bfa45'::uuid, 'England'),  -- Northampton Town
    ('f0f150bc-338e-5770-9376-ebd98051adb1'::uuid, 'England'),  -- Norwich City
    ('f0f669f6-8484-5e99-8afa-6ebbc85fe63e'::uuid, 'England'),  -- Norwich City
    ('c8e302a8-e9ee-54cd-ad9d-513fa2237324'::uuid, 'England'),  -- Norwich City U21
    ('e252813e-6dd3-53cc-8802-a37496a30ad0'::uuid, 'England'),  -- Nottingham Forest
    ('befc4726-4c64-54b0-a992-3222735134c7'::uuid, 'England'),  -- Nottingham Forest FC
    ('8f85d847-df5d-5de3-90f2-49d4c7a210a7'::uuid, 'England'),  -- Nottingham Forest U21
    ('0e6fb373-fba6-5bf7-a2b8-22a0710eda9b'::uuid, 'England'),  -- Nottingham Forest WFC (W)
    ('25fe2586-df4b-56d2-933b-9db210228f3d'::uuid, 'England'),  -- Notts County
    ('790038a7-2b56-5036-a518-5d2753a30ece'::uuid, 'England'),  -- Notts County
    ('403eea35-d3d3-5e09-8755-878297fafe81'::uuid, 'England'),  -- Oldham Athletic
    ('b5522b5b-9df3-513a-9583-cd4b1d1ee7e2'::uuid, 'England'),  -- Oldham Athletic
    ('a2bdb6bb-9f13-56d5-bef0-e28149081c07'::uuid, 'England'),  -- Oxford United
    ('bef9961f-9f2e-59b2-8c81-3271c63ba487'::uuid, 'England'),  -- Oxford United
    ('c7110fc0-13f3-5ec1-a114-cc950306177d'::uuid, 'England'),  -- Peterborough Sports
    ('6525f0c1-5ce9-5c2d-8b3d-08cd8ca0224f'::uuid, 'England'),  -- Peterborough United
    ('949b7dc3-7a37-5935-9048-a69609c2a70a'::uuid, 'England'),  -- Peterborough United
    ('324ba459-dea0-522b-87a8-16876b526b4d'::uuid, 'England'),  -- Plymouth Argyle
    ('4d4c92bc-e559-5efd-b748-bea87a4fa152'::uuid, 'England'),  -- Plymouth Argyle
    ('8fe5b138-4c98-553e-85e7-878aef43f722'::uuid, 'England'),  -- Plymouth Parkway
    ('d037a169-fb79-5b60-98ee-aa574ea03a59'::uuid, 'England'),  -- Plymouth U21
    ('64d1f444-493e-532a-b637-19f515f23ea6'::uuid, 'England'),  -- Poole Town FC
    ('0c082746-40f1-53d5-aa71-51e0eb1723e3'::uuid, 'England'),  -- Port Vale
    ('2af614d7-977f-59d3-9b93-c6ec4e833da9'::uuid, 'England'),  -- Port Vale
    ('5e82eb06-d745-569a-a91b-699470567da2'::uuid, 'England'),  -- Preston North End
    ('2d100a8d-038b-5eb0-a6ef-e3eafd093cd7'::uuid, 'England'),  -- Queens Park Rangers
    ('adee5595-4b05-5a8e-a6d4-3be0de20c556'::uuid, 'England'),  -- Queens Park Rangers
    ('df7edede-4e85-546c-b048-d27d3425a64d'::uuid, 'England'),  -- Quorn
    ('f9ff4d9b-16ac-5d78-bfbe-f06cf346834c'::uuid, 'England'),  -- Racing Club Warwick
    ('877747db-5fbe-5f98-b499-084da882b96a'::uuid, 'England'),  -- Reading
    ('d8f6f6e1-38d7-56e2-a382-c56b7e5c6036'::uuid, 'England'),  -- Reading
    ('1e3c820e-b053-5e39-87de-895cd888c1da'::uuid, 'England'),  -- Reading U21
    ('d18b4fd2-d174-5a2b-9233-b6a87dc9b9a5'::uuid, 'England'),  -- Real Bedford
    ('ba32d96c-f5ea-5941-9aeb-2715dd3c82a4'::uuid, 'England'),  -- Redcar Athletic
    ('65d6266e-492a-536c-a91c-082048834f23'::uuid, 'England'),  -- Redditch United
    ('6c2ab78b-f8d5-5b4b-a7be-44f70ece3bb9'::uuid, 'England'),  -- Rochdale
    ('9461a339-bc9d-5de6-a9eb-a9a89e0f94d6'::uuid, 'England'),  -- Rochdale
    ('0bebddaa-975c-5969-b334-793b00c08f3f'::uuid, 'England'),  -- Rotherham United
    ('f0ac3746-da8e-57fa-a826-ed735b84194d'::uuid, 'England'),  -- Rotherham United
    ('c06a1aef-44be-57dc-9f10-bfe49903d928'::uuid, 'England'),  -- Rushall Olympic
    ('28e5cd23-5876-54e4-9b18-ebb33bbad92d'::uuid, 'England'),  -- Salford City
    ('59f84134-5f32-55b8-a070-f698f729e014'::uuid, 'England'),  -- Salford City
    ('5c750a82-63a9-5e98-a1f7-3594ff227c3a'::uuid, 'England'),  -- Salisbury
    ('9a84f2e7-2560-5401-949e-9201ea69e2e6'::uuid, 'England'),  -- Scunthorpe United
    ('dcaaeeaf-5963-5ad6-8d65-238e445a4125'::uuid, 'England'),  -- Sheffield United
    ('9bd37e7a-aa84-598b-bac1-e2a897afe7b2'::uuid, 'England'),  -- Sheffield United (W)
    ('4830f272-9a0d-5dca-aaca-431a4afe7763'::uuid, 'England'),  -- Sheffield Wednesday
    ('59b70c6a-97c2-593e-a6be-b91309eddb1b'::uuid, 'England'),  -- Sheffield Wednesday
    ('6fb3f7e8-eab8-5ddf-8308-369561d9c478'::uuid, 'England'),  -- Sholing
    ('6c6b398f-ad23-52ce-894e-053aca076c16'::uuid, 'England'),  -- Shrewsbury Town
    ('812ab95c-40d4-566b-9dc6-c6ee33c9fcf9'::uuid, 'England'),  -- Shrewsbury Town
    ('9df2cae1-bf6c-5a33-8211-4d928164119f'::uuid, 'England'),  -- Slough Town
    ('0619c689-15ff-5943-b671-53fa5bbff5a4'::uuid, 'England'),  -- Solihull Moors
    ('c9252a3e-7ae7-5ce8-ae19-1fa0210d7b93'::uuid, 'England'),  -- Southampton U21
    ('691485a0-d1d3-5b60-9c45-8ad29ac9e51d'::uuid, 'England'),  -- Southampton (W)
    ('13a47bd7-087c-5299-aa77-c46fa9499103'::uuid, 'England'),  -- Southampton W
    ('b38c52df-392f-5fc0-8e57-95862200445d'::uuid, 'England'),  -- Southend
    ('a2cfba06-916b-5da8-90b4-5f08bcd595ad'::uuid, 'England'),  -- Southend United
    ('af94fac5-cf33-5adb-8616-ad42d37933aa'::uuid, 'England'),  -- Stamford AFC
    ('adc7e052-2e60-5184-ba07-e111f432c2e8'::uuid, 'England'),  -- Stevenage
    ('39ce8589-c684-523e-84d7-0b61fc9d544d'::uuid, 'England'),  -- Stockport County
    ('651abff3-11d6-5771-bd55-9152ec7ff244'::uuid, 'England'),  -- Stockton Town
    ('3c49cb05-0d6e-522c-969b-31e62c58062c'::uuid, 'England'),  -- Stoke City
    ('54d2ea4e-c8b0-5191-8647-01db298c77a5'::uuid, 'England'),  -- Stoke City
    ('692aa47e-5576-53b2-bb20-ac2f9e2fc74c'::uuid, 'England'),  -- Stoke City U21
    ('1afda567-68c3-5bd6-a7c4-bfdebe08480f'::uuid, 'England'),  -- Stourbridge
    ('c9931d21-474d-5dcb-812c-9d466aa8003e'::uuid, 'England'),  -- Stratford Town
    ('ad8a71cc-5051-55a3-ac3e-1de0fcef8ae3'::uuid, 'England'),  -- Sunderland
    ('98109e3d-c980-5986-b271-d15ffc5b8edc'::uuid, 'England'),  -- Sunderland (W)
    ('eaf07cfd-e83b-528c-b78a-de5c2c07eb6e'::uuid, 'Wales'),  -- Swansea
    ('51d2013d-8d7a-5638-89c3-53540763196a'::uuid, 'Wales'),  -- Swansea City
    ('b002e165-93d1-53be-be82-fab6c610f607'::uuid, 'Wales'),  -- Swansea City
    ('1d4b81f1-b1f1-5a7a-9d39-11a2ceb56c11'::uuid, 'England'),  -- Swindon Town
    ('89a2f314-fb4e-54b1-aebf-f51838fefc4e'::uuid, 'England'),  -- Swindon Town
    ('bc88c573-a6a6-5e5d-86c1-e62a690a4d37'::uuid, 'England'),  -- Tamworth
    ('bd6623cb-b96c-59ed-8773-be2bba241cbe'::uuid, 'England'),  -- Taunton Town
    ('f05ee411-f42b-53c3-895c-5f29b61c66ad'::uuid, 'England'),  -- Tonbridge Angels
    ('09710b41-197b-5cb5-af22-67d8a4d7717a'::uuid, 'England'),  -- Torquay United
    ('9df3f095-8ac6-5692-be40-4c95d6196831'::uuid, 'England'),  -- Tottenham Hotspur
    ('b3e7a742-6cf8-565a-9e5b-3b724937be61'::uuid, 'England'),  -- Tottenham Hotspur U21
    ('f87d97d7-f9dc-59b2-b2c7-3fe5b870d18d'::uuid, 'England'),  -- Tottenham Hotspur (W)
    ('1dd243aa-92f7-5a5e-bc82-102945524882'::uuid, 'England'),  -- Tranmere Rovers
    ('c239046e-2374-5834-8f86-13cd397954ce'::uuid, 'England'),  -- Tranmere Rovers
    ('a67c0fb3-7b65-5ad3-a707-06ab9b1c3e28'::uuid, 'England'),  -- Truro City
    ('471c2800-50c1-5870-b940-a52d675c41ec'::uuid, 'England'),  -- Uxbridge
    ('5e9e4467-98ca-59a1-b2e1-6cf1c76af9b0'::uuid, 'England'),  -- Walsall
    ('b2de4222-aff3-5d1a-8c21-b878b1e02eb1'::uuid, 'England'),  -- Walsall
    ('812d1e24-44a5-591e-bba2-436e17023801'::uuid, 'England'),  -- Walton and Hersham
    ('1ffd5828-3fe7-5ad5-b357-b9d5d44e0778'::uuid, 'England'),  -- Warrington Town
    ('20d8e56d-f2b2-523a-b90a-8157e1e976f8'::uuid, 'England'),  -- Watford
    ('c3e313f0-2192-5750-95aa-a26a3b4bb3eb'::uuid, 'England'),  -- Watford (W)
    ('70e0bbb6-9adb-560c-bec6-d3bc1b23c073'::uuid, 'England'),  -- West Bromwich Albion
    ('df027f74-1417-525e-820f-21a8dc36bc46'::uuid, 'England'),  -- West Bromwich Albion
    ('f1e65091-e08e-52cb-8268-c3f2abc84c9f'::uuid, 'England'),  -- West Bromwich Albion U21
    ('582d9c27-d790-5efe-8037-e0aa7c79f94c'::uuid, 'England'),  -- West Ham United
    ('a20dcb8b-3260-579f-ba5b-8abfeed1dc27'::uuid, 'England'),  -- West Ham United
    ('d8dd0163-78a4-5733-93ee-a3e0cad4debd'::uuid, 'England'),  -- West Ham United U21
    ('92045bc6-9700-55e7-ab70-02fb3c322420'::uuid, 'England'),  -- West Ham United (W)
    ('be47ccc7-740a-5652-8a0e-6a60db01d6dc'::uuid, 'England'),  -- Weston Super Mare
    ('ec03e23c-795f-5084-b4d3-2f53776d46d1'::uuid, 'England'),  -- Whitby
    ('e0752292-d080-50c2-8c7c-93c02ad5a92b'::uuid, 'England'),  -- Whyteleafe
    ('15ebcf27-711d-5507-86cb-bd0cd624970f'::uuid, 'England'),  -- Wigan Athletic
    ('5e591efa-b9d4-5d49-82b7-2766fb102d66'::uuid, 'England'),  -- Wigan Athletic
    ('f85522fd-204c-5a15-b5fd-038b3ad40489'::uuid, 'England'),  -- Wimborne Town
    ('4dda2241-bdb6-5776-b48d-874edcfb4528'::uuid, 'England'),  -- Wolverhampton Wanderers
    ('94443bc8-8784-5354-8015-380da04e9cff'::uuid, 'England'),  -- Wolverhampton Wanderers
    ('8da941c0-ba15-51e7-81de-43ea17f5c89c'::uuid, 'England'),  -- Wolverhampton Wanderers U21
    ('60bf6979-057d-561e-a3c4-d9521357b9d9'::uuid, 'England'),  -- Wolverhampton WFC (W)
    ('f5cdb413-5bf4-5568-8789-1c5bae707195'::uuid, 'England'),  -- Worcester
    ('19281314-9a51-5274-9418-ae719da070cc'::uuid, 'England'),  -- Workington
    ('29c7f530-428f-5b42-aca0-ff72a181e289'::uuid, 'Wales'),  -- Wrexham
    ('c2559d21-ad6e-524b-8774-449a068bb76d'::uuid, 'Wales'),  -- Wrexham
    ('de689cb9-70d2-5705-b8ee-1531fb3b335d'::uuid, 'Wales'),  -- Wrexham
    ('9cadedbb-5940-593e-99ba-33692c8f227c'::uuid, 'England'),  -- Wycombe Wanderers
    ('d4af12b6-e114-54b3-aa3d-3e45c457b7bd'::uuid, 'England'),  -- Wycombe Wanderers
    ('34a3637b-4475-5b7d-af40-e2e7624fc438'::uuid, 'England'),  -- Yate Town
    ('1277a509-4c41-5b25-8fd7-10f640285d86'::uuid, 'England'),  -- Yeovil
    ('47f96327-419d-5d69-bbaf-9ab49e86f9c9'::uuid, 'England'),  -- York City
    ('bc000a74-7f31-5f37-9757-3283d400e98e'::uuid, 'England'),  -- York City
    ('fc9180e1-d68f-5a0e-834b-8aac4759b5d2'::uuid, 'Estonia'),  -- FCI Levadia
    ('5a23e804-71b6-58b9-8603-0b8ef0fc41c4'::uuid, 'Estonia'),  -- FC Kuressaare
    ('13cf3316-b2aa-59ca-9810-34de7ddf82d6'::uuid, 'Estonia'),  -- Flora Tallinn
    ('8d4cbb42-f111-5259-9a5a-17e0d9aab7d6'::uuid, 'Estonia'),  -- Harju Jalgpallikool
    ('6c8f05a5-9412-58a5-a53a-8c46d6b15297'::uuid, 'Estonia'),  -- Narva Trans
    ('f23122f0-64a1-5f92-847f-33f5b3cc2e6a'::uuid, 'Estonia'),  -- Nõmme JK Kalju
    ('c89a1ad8-0bf8-51f2-a509-f5551547ba9a'::uuid, 'Estonia'),  -- Nõmme United
    ('9209cd50-2efc-52f8-80d7-2ed4c7705e82'::uuid, 'Estonia'),  -- Paide Linnameeskond
    ('7e875db1-2522-56df-be30-5dfeaecff2f5'::uuid, 'Estonia'),  -- Pärnu JK Vaprus
    ('ca77c848-450d-5693-a9a2-47f691488995'::uuid, 'Estonia'),  -- Tammeka
    ('312915b1-0d68-52d0-a1a2-a4c5bedcaaad'::uuid, 'Faroe Islands'),  -- 07 Vestur
    ('742d1e91-7ce8-54ce-a900-920084ae9ac9'::uuid, 'Faroe Islands'),  -- AB Argir
    ('93a10a1a-cfb3-5b07-875c-f9e2bd8666a7'::uuid, 'Faroe Islands'),  -- B36 Tórshavn
    ('f90928bd-7f03-5689-9b86-80e6104f3830'::uuid, 'Faroe Islands'),  -- B68 Toftir
    ('1af441cd-2c86-56e7-9718-36461381ebe1'::uuid, 'Faroe Islands'),  -- EB/Streymur
    ('a7da3972-c300-564c-a797-be97f5722ca0'::uuid, 'Faroe Islands'),  -- HB Tórshavn
    ('c72bf13e-1412-5306-a0c5-bb3406fcca5a'::uuid, 'Faroe Islands'),  -- NSÍ Runavík
    ('c18c58f8-664b-5823-8adb-11a7c7a176ee'::uuid, 'Faroe Islands'),  -- Skála
    ('1cd994f8-64cf-5345-b387-2b034e3accb8'::uuid, 'Faroe Islands'),  -- Víkingur
    ('5faf5092-eed6-5244-a55a-4ff7ebed9563'::uuid, 'Finland'),  -- AC Oulu
    ('0b380c44-314f-581a-bdd2-9046c48efd0e'::uuid, 'Finland'),  -- EBK (W)
    ('4328a122-dfa4-50e4-b86f-77a55f169b74'::uuid, 'Finland'),  -- FC Inter Turku
    ('c5a75fe7-b191-5c41-a624-1d4c5e04da6c'::uuid, 'Finland'),  -- Gnistan
    ('37dc3216-1b6f-5a9d-9aee-9869e659778c'::uuid, 'Finland'),  -- HJK
    ('fa7662a3-32c7-58b1-9a44-5cb95cc3679e'::uuid, 'Finland'),  -- HJK
    ('afea8107-ac04-5b83-91b0-a1d43f2ab5b5'::uuid, 'Finland'),  -- IF Gnistan
    ('ed4a7fa0-21db-5456-a714-9cddf31f8b92'::uuid, 'Finland'),  -- KuPS
    ('6d8b737b-9fdd-533e-8239-eacbb075b534'::uuid, 'Finland'),  -- Oulu
    ('1769bb4e-5523-5b5f-ac83-a5b60b20a802'::uuid, 'Finland'),  -- VIFK (W)
    ('9d181579-b3cd-5785-b77e-b720664b9b30'::uuid, 'Finland'),  -- VPS
    ('e834a312-a338-509f-bd50-ef0ad7059f9c'::uuid, 'Finland'),  -- VPS
    ('1b98da44-6fa4-5fe9-96d2-32a4b7973613'::uuid, 'France'),  -- AC Ajaccio
    ('ae37c1e1-466e-5774-93c5-803f3399da3b'::uuid, 'France'),  -- Amiens
    ('abe8215a-e29a-5655-82f0-eecb0f80f067'::uuid, 'France'),  -- Angers
    ('0858fd3e-8323-5388-aca8-f979ecf0f6eb'::uuid, 'France'),  -- Angouleme CFC
    ('406911c2-2a7f-5252-9216-7fb0612dee79'::uuid, 'France'),  -- Bayonne
    ('e0159e32-192f-5e53-8797-dc07343ceeff'::uuid, 'France'),  -- Biesheim
    ('7b731d0b-2d97-5aa9-903c-d93621add89a'::uuid, 'France'),  -- Bordeaux
    ('e9150449-29b6-580c-8648-27da77c0dd48'::uuid, 'France'),  -- Bourg en Bresse Péronnas
    ('06fd26ff-81d5-5109-bc3c-e9f537211cd1'::uuid, 'France'),  -- Brest
    ('9fd11366-9adf-5ced-8a4a-41d08c044be3'::uuid, 'France'),  -- Caen
    ('c471328b-f3fc-5946-bf81-bfe788205e9b'::uuid, 'France'),  -- Cannes
    ('525ff607-e1f0-5600-bc3e-9c0e30af46ee'::uuid, 'France'),  -- Chambly
    ('66ebdf16-878b-53cf-882a-6085aff02823'::uuid, 'France'),  -- Châteauroux
    ('6e7a60aa-6266-5edd-b7cd-d7e697099b8b'::uuid, 'France'),  -- Chauray
    ('47a4f17d-d0f6-5bcf-90ee-4594150769e0'::uuid, 'France'),  -- Clermont Foot
    ('8073f748-68db-5e96-aae2-5b63790e71c2'::uuid, 'France'),  -- Clermont Foot
    ('d9edc8ad-bedd-5a93-a7e6-785611d6d691'::uuid, 'France'),  -- Colmar
    ('ccbdd986-397c-506f-a64c-b3e2a17874fd'::uuid, 'France'),  -- Concarneau
    ('e3c859c4-da9b-502c-9a13-727b2ef415bd'::uuid, 'France'),  -- Dieppe
    ('265198fc-bd64-50e5-9b4e-4f2fbb75920b'::uuid, 'France'),  -- FC Fleury 91
    ('9d3c7059-89d3-5617-899d-0148cbe89647'::uuid, 'France'),  -- FC Lorient
    ('7947dbba-1460-5f98-9863-0e36c1ff05c3'::uuid, 'France'),  -- FC Metz
    ('e47b7285-3df4-5438-891d-98dac78b492d'::uuid, 'France'),  -- FC Nantes
    ('19f1ea9a-a392-5a42-ac1c-128cc9eae10e'::uuid, 'France'),  -- Feignies-Aulnoye
    ('1db9fe53-550e-5635-991c-e8b32e06ae3a'::uuid, 'France'),  -- Fleury Merogis U.S (W)
    ('be59070d-b4bf-52ce-ab5e-c292da28998c'::uuid, 'France'),  -- Granville
    ('2cfd53c5-9bfa-5a71-88d9-7a4e7d2c1152'::uuid, 'France'),  -- Haguenau
    ('18357634-3e9c-5148-a342-adc6f45d2eff'::uuid, 'France'),  -- Le Havre
    ('c38569be-913a-5fe8-880b-fd1a95599f6a'::uuid, 'France'),  -- Le Havre (W)
    ('6a5404fb-28a2-58a8-92a3-527954e0240a'::uuid, 'France'),  -- Le Mans
    ('993d2d38-58f1-59d1-9f33-372c3ba502f1'::uuid, 'France'),  -- Lens (W)
    ('e7af43f0-a17b-5698-a029-04c5bfa425d9'::uuid, 'France'),  -- Le Poire Sur Vie
    ('af5829d3-30a9-530f-8850-44a2b7085a34'::uuid, 'France'),  -- Le Puy
    ('44cb412d-2b86-5128-801a-43403ef41345'::uuid, 'France'),  -- Les Herbiers
    ('1ccc5814-a88a-5df8-8f9f-f326c0750624'::uuid, 'France'),  -- Lille
    ('59338d9c-4e50-5b76-b07b-a69546ec63d3'::uuid, 'France'),  -- Lorient
    ('ca827526-d94c-594f-b84a-828ea1951d13'::uuid, 'France'),  -- Lorient
    ('217f13ac-2fd6-5a86-af03-6077d83b5d34'::uuid, 'France'),  -- Lusitanos
    ('6f551d32-16b7-51af-959a-a404571f48b4'::uuid, 'France'),  -- Marseille
    ('193c3898-f3e2-5828-8d60-ad88d3c84b96'::uuid, 'France'),  -- Marseille (W)
    ('8f9457b9-61d4-51e4-a265-23d33a8bb14f'::uuid, 'France'),  -- Martigues
    ('de445da3-1be4-5c21-9017-ef529f2f087f'::uuid, 'Monaco'),  -- Monaco
    ('313c4085-5d96-56c7-b27b-48088a3b770f'::uuid, 'France'),  -- Montpellier (W)
    ('8a840e33-f244-5053-bdee-11a1f871bcb2'::uuid, 'France'),  -- Nantes
    ('97322a8b-7988-585b-b0e3-feba6e68615c'::uuid, 'France'),  -- Nantes (W)
    ('de0f4569-9ddb-5bcb-af6c-92e1073f50d4'::uuid, 'France'),  -- Nice
    ('72f95c7d-5a7f-5207-be13-a1d5f456ce7e'::uuid, 'France'),  -- Niort
    ('b98d8ff8-8252-5b8b-bd0b-46d018d4a38c'::uuid, 'France'),  -- OL Lyonnes (W)
    ('2713804b-0de3-5d23-a0e6-a99151f96fa0'::uuid, 'France'),  -- Orléans
    ('a61ce112-12ee-5d93-bccb-6fd6dcbb126f'::uuid, 'France'),  -- Paris 13 Atlético
    ('6aa0b017-4e72-524f-bc1a-9cee2cbe4ffe'::uuid, 'France'),  -- Paris FC (W)
    ('751e8436-ea3b-5f60-91aa-57145454db52'::uuid, 'France'),  -- Paris Saint-Germain
    ('ce5f77c0-4608-5439-8e43-ff8a48a0b78d'::uuid, 'France'),  -- Paris Saint Germain (W)
    ('4d4f55e2-33fb-5c3e-9eb3-cedc418410ca'::uuid, 'France'),  -- Pontivy
    ('9a589dcb-6d9b-58f3-ad59-3c263382c67d'::uuid, 'France'),  -- Quevilly
    ('d9e6661d-0340-5423-84f8-352cc9225969'::uuid, 'France'),  -- Red Star
    ('e1d47ea2-97f8-5735-9c92-a2caef66a195'::uuid, 'France'),  -- Red Star
    ('4c265469-ab0d-5909-90af-91b8f77e63d4'::uuid, 'France'),  -- Reims
    ('a6fd2bf8-c106-5ff9-a81e-8843c3b98810'::uuid, 'France'),  -- Rodez
    ('62f47f08-6d90-52bf-831c-89474e54beae'::uuid, 'France'),  -- Rouen
    ('65d8e560-4465-5d91-80a6-8ec9dbd23c6e'::uuid, 'France'),  -- Saint-Étienne
    ('4c5ad991-0da2-53c5-9b10-3e919c1a7854'::uuid, 'France'),  -- Saint Malo (W)
    ('8bb387ea-e82d-5cee-a3de-b3b849dd641b'::uuid, 'France'),  -- Saumur Olympique
    ('d95b9c40-37c4-5b9d-b271-4e1cace35f53'::uuid, 'France'),  -- SC Aubagne Air Bel
    ('4bfe038e-3bff-55e2-b2d3-61ad5f143e64'::uuid, 'France'),  -- SC Bastia
    ('700df24f-a69c-51be-ab31-8a262fe6f338'::uuid, 'France'),  -- Stade Brestois 29
    ('7b0a85e1-e52b-535c-9b62-7e6102c2b291'::uuid, 'France'),  -- St. Colomban Locmine
    ('5287421d-3847-5c44-bd83-e29e44b0f1f1'::uuid, 'France'),  -- Strasbourg (W)
    ('69c8abab-8bbb-589b-b64c-4207a3af1e58'::uuid, 'France'),  -- Tarbes
    ('d35871e2-89bf-5a6a-a35d-fd4301cbf123'::uuid, 'France'),  -- Thionville Lusitanos
    ('340e48e6-31e9-544d-a3cb-a39f1d8c0902'::uuid, 'France'),  -- Toulouse
    ('bbfbf668-3846-5abc-9611-69768a32b24b'::uuid, 'France'),  -- Toulouse
    ('6f846f5a-b680-551d-8bee-f09b11161ce8'::uuid, 'France'),  -- Toulouse (W)
    ('33260057-97d2-5d70-988d-3a6ef4149d57'::uuid, 'France'),  -- Valenciennes
    ('b937c799-a458-5a16-be25-22551b793805'::uuid, 'France'),  -- Versailles
    ('2e01795b-cccd-5f59-bdc0-919bd745a4d2'::uuid, 'France'),  -- Villefranche Beaujolais
    ('10aff4e0-d05d-5a25-9172-81bb9e8e79f7'::uuid, 'Georgia'),  -- Dila Gori
    ('8042fe08-5790-5da7-804c-c7c9ab353b82'::uuid, 'Georgia'),  -- FC Gagra
    ('0383a263-6fe8-5ede-a1e6-2639cd9b8898'::uuid, 'Georgia'),  -- FC Meshakhte Tkibuli
    ('b0af9770-ff7a-5bef-8348-af239577cbfc'::uuid, 'Georgia'),  -- FC Rustavi
    ('1466fdc9-83eb-5da6-8793-3424a7b1fdd9'::uuid, 'Georgia'),  -- FC Samgurali Tskhaltubo
    ('70227f08-bd14-5a1c-ac5d-07d50d9763df'::uuid, 'Georgia'),  -- Iberia 1999
    ('6aeff034-3b7f-5482-9ed7-c35c54945453'::uuid, 'Germany'),  -- 1860 München
    ('92accc3d-ef49-53ad-a6f0-961198791d06'::uuid, 'Germany'),  -- 1. FC Köln
    ('42c4ac6b-6ccc-5966-b7c3-56cedc0a5380'::uuid, 'Germany'),  -- 1. FC Nürnberg
    ('6e114f5d-4d12-5cf2-9cd9-28999cd08e77'::uuid, 'Germany'),  -- 1. FC Nürnberg
    ('aace8eb2-059b-572d-8eab-7fb5afa8417d'::uuid, 'Germany'),  -- 1.FC Nurnberg W
    ('e00bdbae-2b90-59df-b240-0547453dd881'::uuid, 'Germany'),  -- 1. FC Phönix Lübeck
    ('489b08b3-67f3-5f68-966f-2d4114560004'::uuid, 'Germany'),  -- 1. FC Union Berlin
    ('f8528e7c-1583-5517-8aab-8f827bdafb59'::uuid, 'Germany'),  -- 1. FSV Mainz 05
    ('3e8884ff-ed9b-536d-829a-755275920dfa'::uuid, 'Germany'),  -- Alemannia Aachen
    ('28d56c8a-efb1-50d4-8765-d377f502968c'::uuid, 'Germany'),  -- Ansbach
    ('bb48ca55-0c06-59dc-93bd-466fcb1fd53f'::uuid, 'Germany'),  -- Augsburg II
    ('95c57464-1e7b-5430-ba8f-74dc55ac473b'::uuid, 'Germany'),  -- Babelsberg
    ('786b3d4b-02a7-58fd-b482-773062ca6014'::uuid, 'Germany'),  -- Bayer 04 Leverkusen
    ('891e6bb1-12f7-5de5-af74-376fafbd6b6b'::uuid, 'Germany'),  -- Bayer Leverkusen
    ('9e85aed4-e740-5418-b8eb-50cb117472dd'::uuid, 'Germany'),  -- Bayer Leverkusen
    ('48cd6d86-4e75-54a4-bb8d-72c557bdf3d1'::uuid, 'Germany'),  -- Bayern München
    ('104b5cea-8360-52f7-8dd9-3de290993cf4'::uuid, 'Germany'),  -- Bayern München II
    ('6343f675-83c3-5377-bfb5-1efaae1ba413'::uuid, 'Germany'),  -- Bayern München (W)
    ('b00379e8-c0bf-5b0f-a71f-6648a430a8e4'::uuid, 'Germany'),  -- Bayern Munich W
    ('0c83b638-ed61-57e3-8734-17e944e0003d'::uuid, 'Germany'),  -- Bergisch Gladbach
    ('c3f65591-ad2f-5ced-ba1d-1589f8d21ca9'::uuid, 'Germany'),  -- BFC Dynamo
    ('7cd71256-2b46-5a51-9d31-333d0a2e0d88'::uuid, 'Germany'),  -- BFC Preussen
    ('c5f3a7c4-f3c3-5d97-af8c-30554193afd3'::uuid, 'Germany'),  -- Bornheim
    ('7a5455a5-fb50-5e1d-8a18-d440e9fd54dc'::uuid, 'Germany'),  -- Borussia Dortmund
    ('e06bd39f-bf5a-5db9-b7b2-ea2d882649a9'::uuid, 'Germany'),  -- Borussia Dortmund II
    ('573dafc1-0210-525f-b4ae-7575dcaa603d'::uuid, 'Germany'),  -- Borussia Mönchengladbach
    ('b4cdea25-2fb6-5978-a714-88f3da8dbecb'::uuid, 'Germany'),  -- Bremer SV
    ('b808d327-3cfb-5d79-b5af-24707fd97658'::uuid, 'Germany'),  -- Carl Zeiss Jena
    ('d9be0a8a-1e66-5981-afbc-ca9ae78b9fcd'::uuid, 'Germany'),  -- Chemnitzer FC
    ('20577d96-e523-5977-9857-457b2aca6ad5'::uuid, 'Germany'),  -- Chlodwig Zulpich
    ('1a86de56-9e90-5ec6-91d0-3f4bb12a00b1'::uuid, 'Germany'),  -- Darmstadt
    ('5d82b9cb-08f0-57a7-b124-c90c4eb0275c'::uuid, 'Germany'),  -- Darmstadt
    ('0a7404c3-93ec-5dc4-a4c2-6ebf530203bc'::uuid, 'Germany'),  -- Dynamo Dresden
    ('a83b41fe-22f1-5b33-b530-4f435414ebfa'::uuid, 'Germany'),  -- Dynamo Dresden
    ('09fa2c73-4f58-5803-8de0-d963f72dd51e'::uuid, 'Germany'),  -- Eimsbütteler TV
    ('e89503a0-f100-5374-917d-5777a1bc07c3'::uuid, 'Germany'),  -- Eintracht Frankfurt
    ('d0aa15e7-b33a-54c6-87ca-f5e637c9b69e'::uuid, 'Germany'),  -- Eintracht Frankfurt II
    ('815d3e9d-0f76-55fd-9cee-a3c1cafceda2'::uuid, 'Germany'),  -- Eintracht Frankfurt (W)
    ('13fb03cb-fcdf-58f8-a5ce-f1889661939e'::uuid, 'Germany'),  -- Eintracht Frankfurt W
    ('a703053b-c437-5125-b7e5-bf11152e5bcb'::uuid, 'Germany'),  -- Eintracht Norderstedt
    ('7abd26e4-137c-5ccc-84cd-36704b335e33'::uuid, 'Germany'),  -- Eintracht Trier
    ('b1345098-ace1-57b5-a771-409d2dc90a47'::uuid, 'Germany'),  -- Elversberg
    ('00564fec-b713-5fd6-aef8-f7079931af8d'::uuid, 'Germany'),  -- Energie Cottbus
    ('29dec243-61f1-57b4-b2e4-ff6ef6f2faab'::uuid, 'Germany'),  -- Energie Cottbus
    ('66a83532-e879-5302-b3bd-a17aa9fa2c8f'::uuid, 'Germany'),  -- Erzgebirge Aue
    ('b72efab5-958b-55a2-8e23-18ee74e2f92a'::uuid, 'Germany'),  -- FC Augsburg
    ('ef7387fa-6c8b-5ad9-976a-a81bcf3378ea'::uuid, 'Germany'),  -- FC Bayern München
    ('cb2f4a5a-73ae-5648-8c53-33f43e2055f2'::uuid, 'Germany'),  -- FC Carl Zeiss Jena (W)
    ('ac3143ad-4e66-570a-ac16-8c9b8adf61a8'::uuid, 'Germany'),  -- FC Heidenheim
    ('bda1829d-6e83-5d59-a8d4-d46484464c81'::uuid, 'Germany'),  -- FC Heidenheim
    ('a47d95d1-c926-5173-8804-05d3b7c49c93'::uuid, 'Germany'),  -- FC Köln II
    ('4e66333b-6a43-50bc-ab7a-28ed7fb8c252'::uuid, 'Germany'),  -- FC Memmingen
    ('c6585c8b-f982-58ae-b890-2f1d5ebe80ef'::uuid, 'Germany'),  -- FC Schalke 04
    ('bb7b7fca-1479-5580-a6f2-43a1c784d7a5'::uuid, 'Germany'),  -- FC Schweinfurt
    ('feac3831-ca65-5b5d-8922-ccd3a6855ea0'::uuid, 'Germany'),  -- Fortuna Köln
    ('59fdd4ad-d007-5710-9ffb-b045eedfd9f9'::uuid, 'Germany'),  -- Fortuna Koln II
    ('b38a7ff5-19e4-5620-8088-857da9588e55'::uuid, 'Germany'),  -- Frechen
    ('701ff082-1a52-5e60-bf13-61d446cd5db3'::uuid, 'Germany'),  -- Freiburg II
    ('b2bcf8f7-1b68-5ed1-b45c-c70aab9c6b19'::uuid, 'Germany'),  -- FSV Frankfurt
    ('5b30bdc7-80aa-5fe8-a0be-480b5127d8b2'::uuid, 'Germany'),  -- Greifswalder FC
    ('a2301532-3700-5f32-8224-00583b996d82'::uuid, 'Germany'),  -- Greuther Fürth II
    ('e17e11a6-15fa-5b6e-a9cc-9cfc581954e9'::uuid, 'Germany'),  -- Hamburger SV
    ('fe42e5e5-8623-5a9b-ad94-6cb238d6f2b6'::uuid, 'Germany'),  -- Hamburger SV
    ('72fcd742-e74e-5a87-bcd5-e083302d45dc'::uuid, 'Germany'),  -- Hamburger SV II
    ('333c4b13-bdf6-5923-8a0b-d0f559cbcd2a'::uuid, 'Germany'),  -- Hamburger SV (W)
    ('aafada8c-0517-5684-9c20-fc6d9f4b4e65'::uuid, 'Germany'),  -- Hamburger SV W
    ('360016a2-42c7-550f-aef0-99430e962363'::uuid, 'Germany'),  -- Hannover 96
    ('80bc08d5-2b61-5049-9473-6ede82d858ca'::uuid, 'Germany'),  -- Hannover 96
    ('bdf90978-717a-52ef-8f5b-bfb025bc10b1'::uuid, 'Germany'),  -- Hannover 96 II
    ('a39baf54-baaa-52f7-a407-54ba013cc563'::uuid, 'Germany'),  -- Hansa Rostock
    ('2430d1e9-e429-53a9-a396-778576066e46'::uuid, 'Germany'),  -- Havelse
    ('24918117-2b36-5f8c-8a84-521d7992c52d'::uuid, 'Germany'),  -- Hennef
    ('e8ba5b81-4eac-5cbc-863e-a3bff5d47b23'::uuid, 'Germany'),  -- Hertha Berlin II
    ('f552c4f6-69ff-5764-b207-77952c3704c9'::uuid, 'Germany'),  -- Hessen Kassel
    ('96cb84c5-bf2c-59aa-a550-dcc3231ac1c9'::uuid, 'Germany'),  -- Hoffenheim
    ('88a61003-e739-530c-8e78-3bd30d6a270e'::uuid, 'Germany'),  -- Hoffenheim II
    ('946b0f36-f083-5b75-9f9e-3bf090803d32'::uuid, 'Germany'),  -- Hoffenheim W
    ('b65c01ee-8d20-5e17-8cc1-0cde35c41092'::uuid, 'Germany'),  -- Homburg
    ('cee73a6e-f112-5df4-a891-0020b01d8ee5'::uuid, 'Germany'),  -- HSC Hannover
    ('8810c580-14d7-58a6-97f4-cd1ea6de41ea'::uuid, 'Germany'),  -- Hurth
    ('22eac938-2485-5d3d-a7a9-31ec42dcd048'::uuid, 'Germany'),  -- Ingolstadt
    ('71ddce2d-a798-5221-9807-89b8c5689697'::uuid, 'Germany'),  -- Jahn Regensburg
    ('e8dad2ab-e94e-5f85-bace-531910a89e1d'::uuid, 'Germany'),  -- Jahn Regensburg
    ('9ef412fa-c06b-5e11-a222-2466533d1131'::uuid, 'Germany'),  -- Kaiserslautern
    ('c1fdee1a-1ab8-56d7-a1c6-40d57306cd1e'::uuid, 'Germany'),  -- Kaiserslautern
    ('fd49557d-20ea-55f2-87f0-a96a44e2b2fd'::uuid, 'Germany'),  -- Kaiserslautern II
    ('d056b71e-b1da-5438-98c7-afbf81d05815'::uuid, 'Germany'),  -- KFC Uerdingen
    ('c294da2b-56f2-5052-967b-4969b975deb1'::uuid, 'Germany'),  -- Kickers Emden
    ('38300572-25e1-515e-a976-25ab8035f51c'::uuid, 'Germany'),  -- Kickers Offenbach
    ('3a177108-3661-5c35-b74e-c2ffc02bc70a'::uuid, 'Germany'),  -- Konigsdorf
    ('453b6bc7-f55b-5132-adb6-db0b22d2ae0e'::uuid, 'Germany'),  -- Lindenthal-Hohenlind
    ('a3fc081d-56fa-507c-b0f4-d6f20c15845d'::uuid, 'Germany'),  -- Lokomotive Leipzig
    ('8b72b587-a71a-5040-80b7-36313b65469f'::uuid, 'Germany'),  -- Magdeburg
    ('9fad2cfa-9917-5ccd-adf8-e365f6f49054'::uuid, 'Germany'),  -- Magdeburg
    ('9dd47a4c-93d0-515c-9368-d133d3ec30a3'::uuid, 'Germany'),  -- Magdeburg II
    ('29020d69-8d5b-5df3-8751-7725d2a3fef6'::uuid, 'Germany'),  -- Mainz 05
    ('6d7efd5e-d18a-5a8a-8d67-0e5a71b4589c'::uuid, 'Germany'),  -- Mainz 05
    ('959d84cb-f8b3-53de-8c75-4fd25c80252b'::uuid, 'Germany'),  -- Meppen
    ('ec022743-35dc-53bd-8b7d-ed0788e3f08d'::uuid, 'Germany'),  -- Merten
    ('d2b0dcfa-5020-566c-a9ee-b788cec1ce29'::uuid, 'Germany'),  -- MSV Duisburg
    ('0c313315-0de6-56c8-bc6f-5e8e340e5260'::uuid, 'Germany'),  -- Neunkirchen-Seelscheid
    ('6e671db8-28ad-5da7-8512-ba5d91d2a288'::uuid, 'Germany'),  -- Nürnberg II
    ('cbced901-b3d1-53ab-9e04-3da3b9f64f66'::uuid, 'Germany'),  -- Nürnberg (W)
    ('b46f3ed7-57eb-5b76-be6f-7155292a2393'::uuid, 'Germany'),  -- Oldenburg
    ('681c4ffa-7a16-541b-bff2-318db7ea4b74'::uuid, 'Germany'),  -- Paderborn
    ('820049b1-ea57-56b5-be3d-c0d2eebffff3'::uuid, 'Germany'),  -- Paderborn
    ('66dbf845-6ff5-5418-80f9-479708349174'::uuid, 'Germany'),  -- Porz
    ('2c00f6d0-1315-5875-ae5d-e2d1d3ab24c5'::uuid, 'Germany'),  -- Preussen Münster
    ('603d1de4-80eb-5240-a8d3-238146472830'::uuid, 'Germany'),  -- RB Leipzig
    ('ac5830ae-cd95-5227-9757-ab64d7e8f6de'::uuid, 'Germany'),  -- RB Leipzig
    ('aa0159f3-d42b-5f51-8601-9a168b66ada0'::uuid, 'Germany'),  -- RSV Eintracht 1949
    ('b6d3178d-9600-5a00-a8cb-8c96d878bc01'::uuid, 'Germany'),  -- RW Essen
    ('73dc3833-ed06-5ce7-8c89-42377ce84908'::uuid, 'Germany'),  -- Saarbrücken
    ('789b95f2-d6b4-5232-9c43-384343f3039f'::uuid, 'Germany'),  -- Sandhausen
    ('1388daf4-0941-5585-9fb1-fedfb5c18887'::uuid, 'Germany'),  -- SC Freiburg
    ('c3e06a71-171a-5761-a804-e72854741d84'::uuid, 'Germany'),  -- Schalke 04 II
    ('804dc0ec-94bf-5526-bf22-879d1123543d'::uuid, 'Germany'),  -- Schöningen
    ('1fe05759-3b51-5902-af99-e6da8ab38645'::uuid, 'Germany'),  -- SC Paderborn 07
    ('0226e145-80d8-5f09-9f19-43a5a068781b'::uuid, 'Germany'),  -- SC Paderborn 07 II
    ('0bac7d4b-dd8b-56df-a1e3-9d6b241e0a9f'::uuid, 'Germany'),  -- SC Weiche Flensburg
    ('28fb8079-e257-5e66-9d83-442f00b98265'::uuid, 'Germany'),  -- SGS Essen (W)
    ('82cd9300-6719-572f-9d16-daf7fa4016d4'::uuid, 'Germany'),  -- SGV Heilbronn-Freiberg
    ('1dfdbe17-c5c4-53b9-9c55-80d830731d7a'::uuid, 'Germany'),  -- Siegburger
    ('52c53585-8604-5050-9c8a-cff45e741d6a'::uuid, 'Germany'),  -- Siegen
    ('e46f65c0-814e-551d-bddc-4ab8631ccfa1'::uuid, 'Germany'),  -- Sonnenhof Großaspach
    ('86a6f7f5-d112-50b9-9fea-bb3ba7da566c'::uuid, 'Germany'),  -- SSV Jeddeloh
    ('acf1df7e-018a-522c-a376-d7a7dac638cc'::uuid, 'Germany'),  -- St. Pauli II
    ('3c6af015-2731-5cb7-b76a-b93d8b2d819c'::uuid, 'Germany'),  -- Stuttgarter Kickers
    ('dc1a6899-ded6-5155-a42c-382ea5c643e1'::uuid, 'Germany'),  -- Stuttgart II
    ('3ecefc60-5c05-5ff7-962d-cf920918e5f4'::uuid, 'Germany'),  -- Stuttgart W
    ('38e2a97f-6b13-5cbc-a605-8910ac9a8e14'::uuid, 'Germany'),  -- SV 07 Elversberg
    ('7a775bef-74fd-5da1-9dc6-9543d11159e2'::uuid, 'Germany'),  -- SV Atlas Delmenhorst
    ('7112155f-5c90-5a5e-a87a-4e17d61adbb9'::uuid, 'Germany'),  -- SV Drochtersen/Assel
    ('7d362af1-d360-5d53-a02f-512d28b36c73'::uuid, 'Germany'),  -- SV Todesfelde
    ('77bf7c02-cc94-5afb-870d-5e3202256b4a'::uuid, 'Germany'),  -- SV Werder Bremen
    ('db29477c-faea-58fb-aa95-91938dab0324'::uuid, 'Germany'),  -- Tasmania Berlin
    ('14986908-5c93-5643-8551-79d5717191a7'::uuid, 'Germany'),  -- TSG 1899 Hoffenheim
    ('dffe43c5-9814-5e38-8c31-a133abb46c58'::uuid, 'Germany'),  -- TSG 1899 Hoffenheim (W)
    ('c4a0567d-d336-5c5a-8d7f-bc1fdfabaeb7'::uuid, 'Germany'),  -- TSV Steinbach
    ('99d868da-fab2-5d13-a829-f7861c596413'::uuid, 'Germany'),  -- Turbine Potsdam (W)
    ('a6336897-0f5b-54ad-9798-1d6c3e20b3dd'::uuid, 'Germany'),  -- Türkgücü München
    ('f5cf7434-edef-54ac-a4a8-7aad1066b144'::uuid, 'Germany'),  -- Ulm
    ('547a521c-5c3e-5ffb-ac53-f55fa8c4b102'::uuid, 'Germany'),  -- Union Berlin (W)
    ('f6d6406f-6021-59ac-88df-a658d8ad6981'::uuid, 'Germany'),  -- Union Berlin W
    ('f6a12216-9237-52bc-a86d-48dc63dd1b0f'::uuid, 'Germany'),  -- Unterhaching
    ('92fd76f2-b3a2-57ae-9786-9bf7cbb8f939'::uuid, 'Germany'),  -- VfB Eichstätt
    ('24910895-5acd-5706-82ce-90b2dd42c7dc'::uuid, 'Germany'),  -- VfB Stuttgart
    ('aa30a5ba-3ea7-5ac8-bfef-21f1ac7f3ca8'::uuid, 'Germany'),  -- VfB Stuttgart
    ('dacf330f-19d7-58b7-b577-e1aa45e8abf9'::uuid, 'Germany'),  -- VfB Stuttgart
    ('c1db2fe4-9cc5-5fe5-bdab-b8f7ecf6a550'::uuid, 'Germany'),  -- VfB Stuttgart II
    ('0942e969-67d3-5216-b64f-cd72830d65c7'::uuid, 'Germany'),  -- VfB Stuttgart (W)
    ('00236ce2-0741-5e05-8ec8-2499e5f80870'::uuid, 'Germany'),  -- VfL Osnabrück
    ('fc294b01-cbfa-57e8-9d0c-dac92d0de47e'::uuid, 'Germany'),  -- VfL Osnabrück
    ('a498a26b-a381-50c3-89bb-516656a6683b'::uuid, 'Germany'),  -- VfL Vichttal
    ('4c648227-4d70-5167-b752-72d8ab73ced7'::uuid, 'Germany'),  -- VfL Wolfsburg (W)
    ('f0eed0fd-6cb7-56e9-9961-2d053a1adab9'::uuid, 'Germany'),  -- VfR Mannheim
    ('ba200896-2a18-5afe-8bfa-8e56d7546aec'::uuid, 'Germany'),  -- Viktoria Köln 1904
    ('88b8ff98-2216-5ec6-8c37-485800dea48c'::uuid, 'Germany'),  -- Waldhof Mannheim
    ('b3e3224e-d2c9-5a95-9910-a9765affc6ea'::uuid, 'Germany'),  -- Waldhof Mannheim
    ('99b25d5c-cda3-57d0-84c1-477ea8b43026'::uuid, 'Germany'),  -- Wegberg-Beeck
    ('302ad66d-c774-5901-a35c-5a6b5e689616'::uuid, 'Germany'),  -- Wehen Wiesbaden
    ('ca985345-97e3-5697-8472-d5723f97372f'::uuid, 'Germany'),  -- Werder Bremen II
    ('b742b44f-e5c0-518b-bb45-e49e2ba2f31b'::uuid, 'Germany'),  -- Wolfsburg
    ('e03cc499-b46a-5962-9164-3d669f2fbe27'::uuid, 'Germany'),  -- Wolfsburg
    ('eeba7fb4-507f-5c1c-993e-de8e18faa2ac'::uuid, 'Germany'),  -- Wolfsburg W
    ('e29accfa-1505-5440-a619-9d2b0d037eec'::uuid, 'Germany'),  -- Würzburger Kickers
    ('d1db70cc-e9ef-51ad-b8f2-0f66aebac930'::uuid, 'Ghana'),  -- Accra Lions
    ('1964ec5b-533a-5453-bdf7-aafede3b5cba'::uuid, 'Ghana'),  -- Asante Kotoko SC
    ('6b0e478e-fb33-5522-aace-878abe60adcf'::uuid, 'Ghana'),  -- Berekum Chelsea
    ('0b8dcd5e-93fa-5b7b-a957-4cfc30e0e884'::uuid, 'Ghana'),  -- Bibiani Gold Stars
    ('60f71909-b497-58a5-b46a-f8d88f5f30ee'::uuid, 'Ghana'),  -- Debibi
    ('6ce7922a-2be4-524f-92b8-724815302c81'::uuid, 'Ghana'),  -- Dreams FC
    ('49231011-da9e-5b28-9a12-2fda5dbf041c'::uuid, 'Ghana'),  -- Holy Stars
    ('bedbb2db-6738-50aa-8418-a9d5e36a75a9'::uuid, 'Ghana'),  -- Karela United
    ('2d9710c4-4d35-58a2-a46f-1bde5a228a34'::uuid, 'Ghana'),  -- Legon Cities FC
    ('101c7e31-4dcf-5943-a506-a95567ffa01d'::uuid, 'Ghana'),  -- Nations FC
    ('44d0d7b0-672c-58be-85d9-469c67187268'::uuid, 'Ghana'),  -- Nsoatreman
    ('b136a649-d909-5d51-8e8b-73ee32356551'::uuid, 'Greece'),  -- AEK Athens
    ('fbc5cd3c-de4b-5e03-bb2e-46346cb22d69'::uuid, 'Greece'),  -- AEK Athens
    ('faa18021-2d8d-504a-a334-53ba55438e03'::uuid, 'Greece'),  -- AE Larissa
    ('c5c3654c-c5b8-5463-8af6-ba79e8430ec5'::uuid, 'Greece'),  -- Aetos Ofryniou
    ('3cb8bc7a-8059-5126-b69b-d79e6b8de4bf'::uuid, 'Greece'),  -- Anagennisi Karditsas
    ('97024a7d-c5e1-5433-ab98-aa4ae4060608'::uuid, 'Greece'),  -- Apollon Kalythion
    ('45a75730-f60a-5705-acb0-2dcc4586396f'::uuid, 'Greece'),  -- Apollon Paralimniou
    ('78ee0394-4e0c-5e24-8380-d821bc7acb62'::uuid, 'Greece'),  -- Aris Thessaloniki
    ('8645cf1d-8dca-501e-8907-f7e473cb2eb0'::uuid, 'Greece'),  -- Aris Thessaloniki
    ('35d1f714-c903-5821-914e-0314878e388b'::uuid, 'Greece'),  -- Asteras Tripolis
    ('b0c22d84-64d2-524c-9982-d934ef5882bb'::uuid, 'Greece'),  -- Asteras Tripolis
    ('b551784e-b9de-5979-93e5-505c5296e2cd'::uuid, 'Greece'),  -- Asteras Tripolis B
    ('9d68b05b-3d28-5653-9879-eff595938529'::uuid, 'Greece'),  -- Athens Kallithea FC
    ('7c45d8b5-b1e9-5c47-b6b5-f0e373e5b36c'::uuid, 'Greece'),  -- Atromitos
    ('8ce77776-957a-5333-83eb-aaa1ce416811'::uuid, 'Greece'),  -- Atromitos
    ('6c83eaa3-8824-5e43-9070-63737ba39559'::uuid, 'Greece'),  -- Doxa Vyronas
    ('aad8d113-5280-547e-927b-74d3dfbb1877'::uuid, 'Greece'),  -- Eleftheroupolis
    ('14e98826-7894-575f-a3b7-8969e5efd2bb'::uuid, 'Greece'),  -- GS Marko
    ('6694baf6-ef9e-5390-8801-373e567c08e8'::uuid, 'Greece'),  -- Hellas Syros
    ('27834fb2-baf2-5e5d-beea-4ddfeb28d067'::uuid, 'Greece'),  -- Ialisos
    ('219c88b3-0c1f-599f-99d5-bdb9c6de40ae'::uuid, 'Greece'),  -- Iraklis
    ('de755b85-76e1-532b-9693-e18f1e48524e'::uuid, 'Greece'),  -- Iraklis
    ('948b168e-929f-5d21-94cf-dd2b5f24f1e1'::uuid, 'Greece'),  -- Kalamaria
    ('32825fcd-83b3-5331-a5ec-606898ed8218'::uuid, 'Greece'),  -- Kalamata
    ('a5820ee1-15c6-543f-a6f4-d20900358c43'::uuid, 'Greece'),  -- Kalamata
    ('39f65adc-a470-5865-9df2-c7e589725379'::uuid, 'Greece'),  -- Kavala
    ('7c9b7a15-9fbd-5d70-a7bf-960c2b103bde'::uuid, 'Greece'),  -- Kifisia FC
    ('4997f628-9a7f-54a8-9933-ad486918d764'::uuid, 'Greece'),  -- Levadiakos
    ('f338f51a-3215-518d-ad32-86d7ff8c91cf'::uuid, 'Greece'),  -- Levadiakos
    ('554415fa-8b63-5da4-b50d-42c9ec081fe3'::uuid, 'Greece'),  -- MAS Ardas Kastanion
    ('ec5921ee-60a6-57d4-9ca1-05c9762453b5'::uuid, 'Greece'),  -- Nestos Chrisoupolis
    ('3018d8c5-8521-5289-a716-799b40b83a03'::uuid, 'Greece'),  -- NFC Volos
    ('42fbadf8-5b65-563a-bb09-f9b020297c4d'::uuid, 'Greece'),  -- NFC Volos
    ('96cd68c7-fc66-57c2-bc43-5d214d3b3492'::uuid, 'Greece'),  -- Niki Volou
    ('9dee8cdb-67f6-571d-b9e9-16b6dfd5aef0'::uuid, 'Greece'),  -- OFI Crete
    ('e1870af1-a7fc-5c4e-93cd-7dbba6558402'::uuid, 'Greece'),  -- OFI Crete
    ('2f78547d-becb-5b1f-952f-c73139abc613'::uuid, 'Greece'),  -- Olympiacos
    ('543c703b-c65f-56fd-8f82-155a363bb213'::uuid, 'Greece'),  -- Olympiacos
    ('c78af8c5-a5f9-5c67-a2df-a11ceac6429f'::uuid, 'Greece'),  -- Olympiacos B
    ('cd2f0d8f-ad9d-5d55-a04f-a413ba150592'::uuid, 'Greece'),  -- Panathinaikos
    ('cdbcf30b-2737-5f4a-846b-4142496c2e4f'::uuid, 'Greece'),  -- Panathinaikos
    ('a8c3f38f-feb0-52dd-ba97-b430cf477d68'::uuid, 'Greece'),  -- Panetolikos
    ('6bcbeee8-9a24-50fe-b637-eb2611dfbc81'::uuid, 'Greece'),  -- Panionios
    ('1b18d648-a682-5083-abf8-de9ade543245'::uuid, 'Greece'),  -- Panserraikos FC
    ('25caff1f-41b3-5542-83e5-92a5d07edaa5'::uuid, 'Greece'),  -- Panthrakikos Komotini
    ('66e9faec-10e7-5842-8845-f51087f19df1'::uuid, 'Greece'),  -- PAOK Thessaloniki
    ('13e4e8d6-ffb8-54af-bad9-c69429d53f21'::uuid, 'Greece'),  -- PAOK Thessaloniki B
    ('9179f182-99d6-5607-8794-932c5f583e12'::uuid, 'Greece'),  -- Pontion Nea Amisos
    ('6c2a5a22-33a1-501a-b626-ac3b87e144b1'::uuid, 'Greece'),  -- Pyrgos AFC
    ('5b318194-ce3a-5e21-84eb-22d1fa806545'::uuid, 'Greece'),  -- Rouf FC
    ('686ba1ce-7b93-5a2f-8d70-ab59ba61fd61'::uuid, 'Greece'),  -- Sidirochori
    ('e47cd708-8baa-5f74-adcf-a48f1e7d7878'::uuid, 'Greece'),  -- Thrakis
    ('2b4c7308-7ecb-5dd6-941e-77d50f855724'::uuid, 'Greece'),  -- Xanthi
    ('32d89b24-ec56-57ae-9f07-7fe729b3268b'::uuid, 'Greece'),  -- Zakynthos APS
    ('bc880428-6089-5abb-a908-58a1f31cb037'::uuid, 'Guatemala'),  -- Antigua Guatemala
    ('cbaa5c58-6227-51ea-b11f-ebef3f87feae'::uuid, 'Guatemala'),  -- Coban Imperial
    ('f1cd1a50-8477-500f-8d93-d2c7f62ff06e'::uuid, 'Guatemala'),  -- Comunicaciones FC
    ('2ae45814-d7e1-5454-94cf-e8cb2cc80909'::uuid, 'Guatemala'),  -- CSD Municipal
    ('0c0117e9-30bf-5c24-ab91-f3abf8c61162'::uuid, 'Guatemala'),  -- Deportivo Malacateco
    ('144beea7-400b-5f1a-9dda-8b50558788e4'::uuid, 'Guatemala'),  -- Deportivo Marquense
    ('b9c94668-488f-578e-8acc-b15f4b4520af'::uuid, 'Guatemala'),  -- Guastatoya
    ('b2b38dd1-addb-5c25-b444-8b3c12f8c6c1'::uuid, 'Guatemala'),  -- San Pedro
    ('24fe556e-307f-54a2-9ed8-85977a4246e5'::uuid, 'Honduras'),  -- Atletico Independiente
    ('0b4de5be-0eb7-5fbf-b5b6-9d3bdfc295fa'::uuid, 'Honduras'),  -- CD Choloma
    ('4653d092-2bfa-5ba2-87d6-a75e01fe70fb'::uuid, 'Honduras'),  -- CD Marathón
    ('2b4d45e6-8f6e-56ee-9fea-d005f6f2f0a8'::uuid, 'Honduras'),  -- CD Olimpia
    ('1fba249b-43e8-581a-aeb4-f3e1569b83f4'::uuid, 'Honduras'),  -- Estrella Roja
    ('e8edbc22-5875-581a-b618-5e74b6266fc9'::uuid, 'Honduras'),  -- FC Motagua
    ('046c808a-fd75-5907-bb29-6f1512a71774'::uuid, 'Honduras'),  -- Genesis FC
    ('0efed9f8-b3a7-552c-9ece-6591d8c13015'::uuid, 'Honduras'),  -- Juticalpa
    ('80c94ceb-991d-5cc9-a305-6df5b3e46a95'::uuid, 'Honduras'),  -- Lobos UPNFM
    ('089420a8-8d51-5cb6-b854-94a38cae497b'::uuid, 'Honduras'),  -- Olancho FC
    ('bda56a40-efce-5a83-aa9a-64e45d8b3a6f'::uuid, 'Honduras'),  -- Platense FC
    ('255d5b30-40b8-521b-bcc4-17e2cf9559ea'::uuid, 'Honduras'),  -- Real España
    ('73f6ea01-9ac9-5e72-bdcb-91c790147344'::uuid, 'Hong Kong'),  -- Eastern District U22
    ('992842b7-c88e-570d-a440-1633ffa64144'::uuid, 'Hong Kong'),  -- Hong Kong FC U22
    ('d1c72844-3b37-5097-8eed-1ae248dde731'::uuid, 'Hong Kong'),  -- Lee Man Warriors U22
    ('266a7c9f-85e1-59d9-81bf-95eb3725434a'::uuid, 'Hong Kong'),  -- Shatin U22
    ('db9dee95-a4a8-5948-9266-cdb632b5a469'::uuid, 'Hong Kong'),  -- Southern District U22
    ('583b3bfe-a001-57b7-85d9-d64c4a058bc8'::uuid, 'Hungary'),  -- Debrecen
    ('b9d32ef2-26f1-57d1-bc9d-7d11e7819420'::uuid, 'Hungary'),  -- Diosgyori VTK
    ('e44f8f90-573f-56fb-9f7f-38dcb184a261'::uuid, 'Hungary'),  -- FC Ajka
    ('6f745e07-a504-5e7c-ab88-025925b3f005'::uuid, 'Hungary'),  -- Ferencváros
    ('c0dabaec-fe08-539d-bf94-f98d7280782d'::uuid, 'Hungary'),  -- Gyirmót
    ('678d41de-9bee-59ff-b17b-58a38dccbd85'::uuid, 'Hungary'),  -- Kazincbarcikai BSC
    ('ade62177-04d3-5b21-aa50-cee6241d44e2'::uuid, 'Hungary'),  -- Kecskeméti TE
    ('4886752c-632d-5959-8813-14d1d10ee4f7'::uuid, 'Hungary'),  -- Kozármisleny
    ('62b0a24b-407e-5325-a7b7-af707d7f7c55'::uuid, 'Hungary'),  -- MTK Budapest
    ('7b4c2ce6-a0bf-538f-8d74-c30baa533815'::uuid, 'Hungary'),  -- Nyíregyháza Spartacus FC
    ('43914108-135a-5f65-866d-e6ff03c9587a'::uuid, 'Hungary'),  -- Paksi SE
    ('ef5a4ab2-0168-5707-b06a-33853f56b8cd'::uuid, 'Hungary'),  -- Soroksár SC
    ('76736c8d-7a39-579b-b30f-6f7007a1e60d'::uuid, 'Hungary'),  -- Szentlőrinc
    ('d4b547ea-d385-51f2-a502-563244b72536'::uuid, 'Hungary'),  -- Tiszakécske
    ('b221aadf-df1c-5e4b-8adb-4be3259578a6'::uuid, 'Hungary'),  -- Újpest
    ('246e6df8-3b96-540e-aa9e-038c5b140146'::uuid, 'Hungary'),  -- Videoton FC Fehérvár
    ('5b2ae84e-8ef3-536b-ab39-9b6457377be5'::uuid, 'Hungary'),  -- Zalaegerszeg
    ('bc3d5eb7-5a03-5b1d-adfa-e4d70e736cb1'::uuid, 'Iceland'),  -- Fram Reykjavík
    ('5beda3bf-a9f1-530d-a05b-8f38d824fc0a'::uuid, 'Iceland'),  -- ÍA
    ('28524c85-29fa-50d5-b79e-21783eccde39'::uuid, 'Iceland'),  -- ÍA Akranes
    ('c449f5ca-2814-50db-abb1-ecf4c44cd2fa'::uuid, 'Iceland'),  -- Víkingur Reykjavík
    ('f7fbca43-243c-5a39-9dbc-9d08bbaa7eb7'::uuid, 'India'),  -- Bengaluru FC
    ('eb1290be-0dbd-5816-853c-4b4ce1fcc226'::uuid, 'India'),  -- Chanmari FC
    ('82791d81-c24d-54e5-ad64-020fef6d0518'::uuid, 'India'),  -- Chennaiyin FC
    ('a7c93b3c-2095-5c8d-96dd-5e9b4213b1d6'::uuid, 'India'),  -- Mohammedan SC
    ('cc3e6549-92bf-5bb8-869d-3b88029decb9'::uuid, 'India'),  -- Nagaland United
    ('3c16e590-2526-5048-af22-5b9c0577e2f6'::uuid, 'India'),  -- Northeast United FC
    ('4566e65c-f4ab-5e3b-a5fb-f8021823f562'::uuid, 'India'),  -- Odisha FC
    ('d15e8fde-04c2-590c-9588-c44b9908fa25'::uuid, 'India'),  -- Odisha FC
    ('83e8e6eb-3323-5491-82b6-849b852628b2'::uuid, 'India'),  -- Punjab FC
    ('f41da21c-d0a9-5e41-8a43-e56657157780'::uuid, 'India'),  -- Punjab FC
    ('b8d97f48-4635-58db-bfea-da50b4d1592f'::uuid, 'India'),  -- SC Delhi
    ('c5a36177-519a-5933-ab04-100ae89913a5'::uuid, 'Indonesia'),  -- Arema
    ('cc0b03c0-a465-53bd-99d4-ac04ee95cad2'::uuid, 'Indonesia'),  -- Bali United FC
    ('5e51b564-002d-5071-902b-578f4fa360e9'::uuid, 'Indonesia'),  -- Barito Putera
    ('10947a92-968e-5578-ac76-68deddd44f90'::uuid, 'Indonesia'),  -- Bhayangkara Presisi Indonesia FC
    ('2dec7929-4ef3-585b-ba53-60bfd5190db6'::uuid, 'Indonesia'),  -- Borneo Samarinda
    ('f898c430-a6ce-5ec2-8f69-b5ad3153ca27'::uuid, 'Indonesia'),  -- Dewa United FC
    ('26697d14-ce71-51bb-a9dd-6af0f5f26084'::uuid, 'Indonesia'),  -- Garudayaksa FC
    ('832bde7e-5771-5d88-b516-f39b5552b550'::uuid, 'Indonesia'),  -- Isenmulang Kalteng
    ('d8353efa-18bd-5e72-9452-7daa7cd48d17'::uuid, 'Indonesia'),  -- Java United F.C.
    ('d7b7209c-04cf-56bd-ab37-5ab3483c5b33'::uuid, 'Indonesia'),  -- Madura United
    ('09ca0317-6be0-58e1-b106-798a466d6297'::uuid, 'Indonesia'),  -- Persebaya Surabaya
    ('f2c82f61-637b-51d0-b293-9402768bef82'::uuid, 'Indonesia'),  -- Persib Bandung
    ('1e3a147f-2a38-564a-bf6b-e37a375cb079'::uuid, 'Indonesia'),  -- Persija Jakarta
    ('180332d1-2713-57b3-a122-439ee7d39096'::uuid, 'Indonesia'),  -- Persijap Jepara
    ('80afa7e6-31bd-5b3b-a35a-22cac3c7ac11'::uuid, 'Indonesia'),  -- Persik
    ('2bbeb38a-3363-5faa-bc32-211bad1520b0'::uuid, 'Indonesia'),  -- Persis Solo
    ('f1ecd441-deeb-5ee1-8151-1e153b70090f'::uuid, 'Indonesia'),  -- Persita
    ('92cff217-5823-5a79-873c-b7221ea28f27'::uuid, 'Indonesia'),  -- PSBS Biak Numfor
    ('b402bde1-c1a7-5e5f-8b06-e51038a3c078'::uuid, 'Indonesia'),  -- PSIM Yogyakarta
    ('b4c48017-9075-57ea-9b11-2588a301be08'::uuid, 'Indonesia'),  -- PSIS
    ('13028692-646e-5515-ad04-c7997af77c93'::uuid, 'Indonesia'),  -- PSM Makassar
    ('e3738ed3-5baf-5989-9717-5684e2ffac5c'::uuid, 'Indonesia'),  -- PSS Sleman
    ('0b93b353-d8ef-53b3-b184-58f4589c0c09'::uuid, 'Indonesia'),  -- Semen Padang
    ('7da5f75f-9e40-5c81-8e7c-102f179ceb30'::uuid, 'Iran'),  -- Aluminium Arak
    ('dacb46bd-49f3-5317-95e6-dfc5d4cd2cd6'::uuid, 'Iran'),  -- Ario Islamshahr
    ('1de7142b-f861-565a-a1cc-31f7d2fe6398'::uuid, 'Iran'),  -- Beasat Kermanshah
    ('f9dd9e0f-5b23-5b56-aa5c-4d0eab47bab3'::uuid, 'Iran'),  -- Chadormalu Ardakan SC
    ('30341fe7-8e67-5d17-a9a7-0ccc69446b3d'::uuid, 'Iran'),  -- Chooka Talesh
    ('945c32ee-bf52-5529-9d46-35d2714fcafb'::uuid, 'Iran'),  -- Damash
    ('0e73850f-fc49-5566-9d8a-c91499e87e8d'::uuid, 'Iran'),  -- Darya Caspian Babol
    ('e830487b-7295-52cc-974a-976f12bd6bb4'::uuid, 'Iran'),  -- Esteghlal
    ('4fcb2794-959c-519c-8c01-5b0ae44dfa9b'::uuid, 'Iran'),  -- Esteghlal Khuzestan
    ('654cd69f-1a28-5323-963c-e3eb0c45094d'::uuid, 'Iran'),  -- Esteghlal Molasani
    ('5e0d43c0-e0b6-59d6-92f6-d121811fb337'::uuid, 'Iran'),  -- Fajr Sepasi
    ('9579c507-b380-55eb-b4d6-db22577b3694'::uuid, 'Iran'),  -- FC Fard
    ('103e640e-6efd-5d57-9489-6e8828b358ed'::uuid, 'Iran'),  -- Foolad Khuzestan
    ('a5a76e5a-f1da-5f06-990f-4bf4be11d5eb'::uuid, 'Iran'),  -- Havadar SC
    ('a80071e9-3d20-542c-b85e-cfed365ec903'::uuid, 'Iran'),  -- Kara Gostar
    ('d98ea588-38fb-5b90-b474-050f404f2c7c'::uuid, 'Iran'),  -- Kheybar Khorramabad
    ('f54eb90a-5abf-57bb-96a4-ea6ba65e5738'::uuid, 'Iran'),  -- Khooshe Talaee Sana Saveh
    ('dd8eb94c-2c10-5969-a092-e2f3e80b4414'::uuid, 'Iran'),  -- Malavan
    ('90b82891-0085-53dd-9c74-0ab201994d25'::uuid, 'Iran'),  -- Mes Kerman
    ('6ae2bf72-e05a-5d5e-bb4f-cc1dc41f20cd'::uuid, 'Iran'),  -- Mes Rafsanjan
    ('3be42e8e-4ad7-5a9d-ba52-ecc9cacbab2f'::uuid, 'Iran'),  -- Mes Shahr Babak
    ('3fa8b441-f884-5b50-bd2e-dfe31e2b0c41'::uuid, 'Iran'),  -- Naft Bandar Abbas
    ('36cc3c7a-e2c4-55a0-b7ea-3ec080efbbcc'::uuid, 'Iran'),  -- Naft Gachsaran
    ('7f21f0e1-3a7d-51a2-ac2e-911647e63b89'::uuid, 'Iran'),  -- Naft Masjed Soleyman FC
    ('21190041-ed5c-5b6f-a564-b3f5e6516160'::uuid, 'Iran'),  -- Nassaji Mazandaran FC
    ('34902a64-40fe-5eef-8f2b-1e7398d32a1e'::uuid, 'Iran'),  -- Niroye Zamini
    ('36b0318c-c71d-5666-aae9-d5284d04950d'::uuid, 'Iran'),  -- Pars Jonoubi Jam
    ('5a795207-f398-5b10-b605-3efbc771dcef'::uuid, 'Iran'),  -- Paykan
    ('693bd22b-eba2-5524-91ac-9600054d3f18'::uuid, 'Iran'),  -- Persepolis
    ('b9c92e81-a2d5-598f-b9b2-3dc667c7c762'::uuid, 'Iran'),  -- Qeshm Island
    ('2489e17d-4ecc-5287-bc0f-1029e1943770'::uuid, 'Iran'),  -- Saipa
    ('0298a3e3-340a-5899-9bf3-4ed6931393e8'::uuid, 'Iran'),  -- Sanat Naft Abadan
    ('7182e3db-c237-571e-b7e5-154ac1108edc'::uuid, 'Iran'),  -- Sepahan
    ('f7a6d819-a00a-5340-81e6-7a181289ca55'::uuid, 'Iran'),  -- Shahin Bandar Ameri
    ('0d0e57c6-6e5a-5788-9179-2b9f697e2030'::uuid, 'Iran'),  -- Shahrdari Astara
    ('d07c36c1-ac7f-5cff-ad9d-c2a4abeafa5b'::uuid, 'Iran'),  -- Shahrdari Hamedan
    ('b0532b2f-e4d1-5bcc-a045-a9f4e8ba5141'::uuid, 'Iran'),  -- Shahr Raz
    ('283614b0-d37a-5d23-a3c0-763a82fd99ca'::uuid, 'Iran'),  -- Shams Azar Qazvin
    ('b1fdb137-5386-521f-9bf6-f783c878bc4b'::uuid, 'Iran'),  -- Van Pars Naqsh Jahan
    ('e6baecb5-d88c-5e1c-91db-189289096d59'::uuid, 'Iran'),  -- Zob Ahan
    ('e9bdeb14-054e-5795-a0f9-2c7ce944d7ca'::uuid, 'Iraq'),  -- Al-Gharraf
    ('d8195ab3-ee5b-51cc-88f4-71795b92782d'::uuid, 'Iraq'),  -- Al-Jolan SC
    ('e39c9ddb-67fc-59b7-ac33-92adef86b224'::uuid, 'Iraq'),  -- Al Kahrabaa
    ('9723ea36-8060-55e1-8896-0e0d8c71148d'::uuid, 'Iraq'),  -- Al Karkh
    ('84d0b234-872d-5ae7-9255-705dc576a597'::uuid, 'Iraq'),  -- Al-Karma
    ('9bec85af-c308-5e84-969d-224de322e57d'::uuid, 'Iraq'),  -- Al Minaa
    ('78cd505e-b20e-5295-9237-4cc4fad948b5'::uuid, 'Iraq'),  -- Al-Mosul
    ('95966232-a320-571c-bd74-dc7948ed5fea'::uuid, 'Iraq'),  -- Al Naft
    ('d3f1c012-91db-55e2-83d5-e9d2a6f932a9'::uuid, 'Iraq'),  -- Al Shorta
    ('e21aa85e-3dd0-539a-99e3-9440aa11174e'::uuid, 'Iraq'),  -- Al Talaba
    ('e1c487bd-5199-5cec-8273-dd2455f9566d'::uuid, 'Iraq'),  -- Al Zawraa
    ('aa90e493-29b3-5c78-96fc-8bbd1c0f0d7c'::uuid, 'Iraq'),  -- Diyala
    ('a6294e72-0615-52a4-b405-df8f88f92b3a'::uuid, 'Iraq'),  -- Duhok
    ('7a0fe0c0-9e27-585e-83fa-07b0b1b7cbd9'::uuid, 'Iraq'),  -- Erbil
    ('5d90029f-f786-5da4-abf0-c13f4fd678b3'::uuid, 'Iraq'),  -- Ghaz Al-Shamal SC
    ('aeea6c06-22a1-59c4-80ce-ecc93dba68e6'::uuid, 'Iraq'),  -- Karbalaa
    ('e92fefc1-a9af-57e3-af8a-d549b699c9fe'::uuid, 'Iraq'),  -- Naft Maysan
    ('627cbecf-dbed-5bd6-b8fd-49d0771d4e1b'::uuid, 'Iraq'),  -- Newroz
    ('5157a15e-dfc8-5774-82fa-2892a9a0d80e'::uuid, 'Iraq'),  -- Zakho
    ('da36ae50-7aae-5ef0-8ba4-3b87963a4049'::uuid, 'Ireland'),  -- Bohemian FC
    ('641d9bc4-9f16-576e-bfc5-9c2da9906bd9'::uuid, 'Ireland'),  -- Bohemians
    ('a0d16ca0-285b-5f04-a223-586720e3a32d'::uuid, 'Northern Ireland'),  -- Derry City
    ('a97a9475-2b85-5f62-a567-04c99e451dd1'::uuid, 'Northern Ireland'),  -- Derry City
    ('5b6cdf1c-c6d2-5675-ae4f-41c7daf3839d'::uuid, 'Ireland'),  -- Drogheda United
    ('c7a08066-e6bb-5cfb-bb64-29605eb49918'::uuid, 'Ireland'),  -- Dundalk
    ('4ad64096-678b-5173-a8ae-7d4fae4bc65e'::uuid, 'Ireland'),  -- Galway United
    ('59f3692e-b2f7-59d4-aea0-8fdfcd84b4b0'::uuid, 'Ireland'),  -- Galway United FC
    ('fbb6d6e7-2ee4-5901-91ee-4d3016dc1ab0'::uuid, 'Ireland'),  -- Gorey Rangers
    ('a2905edb-7ff8-59a6-854f-1949a1e0b7a7'::uuid, 'Ireland'),  -- Killester Donnycarney
    ('3b33df5e-4604-5a3b-9e24-129332c71aa2'::uuid, 'Ireland'),  -- Lucan United
    ('85af6bea-dc43-550d-ba0c-36e2e3599e35'::uuid, 'Ireland'),  -- Malahide
    ('55f81def-25ad-5256-8193-d246de92d92e'::uuid, 'Ireland'),  -- Maynooth University Town
    ('8ae3e39b-8afd-5748-930f-3044122d3bf0'::uuid, 'Ireland'),  -- Portlaoise
    ('e4a44b4d-6bfe-555e-a466-960ec647116c'::uuid, 'Ireland'),  -- Rockmount
    ('62f9119e-893d-5031-afdb-0077bdb8e9ea'::uuid, 'Ireland'),  -- Shamrock Rovers
    ('94e5c421-b605-5cff-b452-2caf764ee3c4'::uuid, 'Ireland'),  -- Shamrock Rovers
    ('7b4f3eca-433f-5837-b970-5d9816aeff4d'::uuid, 'Ireland'),  -- Skerries Town
    ('f25742e3-b72a-51e0-bff1-9de6cfda4fce'::uuid, 'Ireland'),  -- St Michael's
    ('bb148021-36c2-5162-a3d1-459c4b3e7f87'::uuid, 'Ireland'),  -- St Patrick's Athletic
    ('ebbab9f0-cd65-5315-a108-0277682b404b'::uuid, 'Ireland'),  -- St. Patrick's Athletic
    ('925dff05-9af0-5a20-a6e1-06b363abd844'::uuid, 'Ireland'),  -- St Patrick's CY
    ('b5d3b569-1506-57aa-bba3-37f9832c64b4'::uuid, 'Ireland'),  -- Villa FC
    ('cc800ca9-f629-54a8-939a-77f3e7d81657'::uuid, 'Ireland'),  -- Waterford
    ('10e72636-6f6f-5710-af3d-cefd6f926770'::uuid, 'Ireland'),  -- Waterford FC
    ('f21651dd-0e51-5b18-b098-b59777a8713a'::uuid, 'Israel'),  -- Bnei Sakhnin
    ('17770918-735d-56fe-9980-83648e24aeed'::uuid, 'Israel'),  -- Bnei Yehuda Tel Aviv
    ('ee69aa11-889f-539e-8d53-03a1fcccb1ed'::uuid, 'Israel'),  -- FC Ashdod
    ('fa6c5953-1b60-5cda-8f72-2594b948b698'::uuid, 'Israel'),  -- Hapoel Afula
    ('4e287347-deba-5b3d-83d3-a9dded2be2a2'::uuid, 'Israel'),  -- Hapoel Beer Sheva
    ('e54a2388-36ca-55f4-b8d1-84b6614286d5'::uuid, 'Israel'),  -- Hapoel Bnei Musmus
    ('5549167c-cece-5fce-b24d-3f65079fb38a'::uuid, 'Israel'),  -- Hapoel Hadera
    ('362e5562-3af7-5eb5-b1c3-53e5ad0c16da'::uuid, 'Israel'),  -- Hapoel Haifa
    ('6012e604-f56d-58b1-ae1d-6eb5cc1e142d'::uuid, 'Israel'),  -- Hapoel Haifa
    ('5348c96f-88de-5d59-9858-b5f2f79d37df'::uuid, 'Israel'),  -- Hapoel Herzliya
    ('17d27fca-e7ce-55ac-9a27-c037605aafce'::uuid, 'Israel'),  -- Hapoel Ironi Akko
    ('9612994a-152b-55a3-bcfc-a83b8d536b3e'::uuid, 'Israel'),  -- Hapoel Ironi Kiryat Shmona
    ('5e595937-9b12-52e8-b067-dc3a5ad346d2'::uuid, 'Israel'),  -- Hapoel Jerusalem
    ('e3c8959d-cef8-52f2-a4cc-4e26c21b94dc'::uuid, 'Israel'),  -- Hapoel Kfar Saba
    ('d85a9999-45e2-5f5e-a7fd-74b20c9297e7'::uuid, 'Israel'),  -- Hapoel Kfar Shalem
    ('297b02f4-a200-54e5-9820-99d1c4001b92'::uuid, 'Israel'),  -- Hapoel Mahane Yehuda
    ('f5c362d8-32d4-577b-998c-378390daf6e6'::uuid, 'Israel'),  -- Hapoel Petah Tikva
    ('e34291c1-9489-5f1b-bbfb-1afb5244ca39'::uuid, 'Israel'),  -- Hapoel Raanana
    ('adc25e59-e71b-5111-9a6e-f9a4fbd2fa44'::uuid, 'Israel'),  -- Hapoel Rishon LeZion
    ('8c6cf0dc-0b15-59b9-aa8b-35dc33afc32c'::uuid, 'Israel'),  -- Hapoel Tel Aviv
    ('d538ec9b-8d48-51d0-bc43-39ca54e25c12'::uuid, 'Israel'),  -- Hapoel Tel Aviv
    ('0a5c1a0f-4d65-5ad5-bdc7-56b521d0f9e0'::uuid, 'Israel'),  -- Holon Yermiyahu
    ('5a82352c-65f2-520b-9f61-d754e6ace6c3'::uuid, 'Israel'),  -- Ironi Kiryat Shmona
    ('d2cf5843-28f3-5aae-8f16-04c458ab8db9'::uuid, 'Israel'),  -- Ironi Modiin
    ('feaa57be-959c-57a8-95bb-652a78138826'::uuid, 'Israel'),  -- Ironi Nesher
    ('162297aa-60cb-5d92-a785-98e87ecaf28f'::uuid, 'Israel'),  -- Ironi Tiberias
    ('549bb149-50e6-5226-95ad-76190cbcbc20'::uuid, 'Israel'),  -- Jerusalem FC
    ('af7e2b15-b5ce-5057-976e-3c82ebc74068'::uuid, 'Israel'),  -- Kiryat Yam
    ('6d743203-fb53-5c2a-a106-c190d485dd45'::uuid, 'Israel'),  -- Maccabi Ahi Nazareth
    ('741ae85b-dddd-5c68-bb28-32a9df49127b'::uuid, 'Israel'),  -- Maccabi Bnei Raina
    ('10981fc5-1522-59c2-9c0a-885a5e6d0d55'::uuid, 'Israel'),  -- Maccabi Herzliya
    ('b811168d-902c-59fb-b63f-ca6e9886c838'::uuid, 'Israel'),  -- Maccabi Kabilio Jaffa
    ('468b8e29-9125-5fad-8987-526bea337596'::uuid, 'Israel'),  -- Maccabi Kiryat Gat
    ('aff71140-d883-5ead-bfee-e03dea8cd67d'::uuid, 'Israel'),  -- Maccabi Netanya
    ('29907b54-c7d5-5b29-bce5-2e01e18c8059'::uuid, 'Israel'),  -- Maccabi Petach Tikva
    ('1fe8a80b-4c68-508f-8321-d4711ac192b0'::uuid, 'Israel'),  -- Maccabi Petah Tikva
    ('58459d4f-7925-5930-88fa-9535e4fb4124'::uuid, 'Israel'),  -- Maccabi Tel Aviv
    ('2e997558-b8ca-576a-98cd-9f4175c08242'::uuid, 'Israel'),  -- M. Ironi Ashdod
    ('277b7da1-6b09-521d-b90e-6b1bc83ca118'::uuid, 'Israel'),  -- M. Ironi Kiryat Malachi
    ('705bb166-15e3-5418-8451-7061adcc09b6'::uuid, 'Israel'),  -- M. Kiryat Ata-Bialik
    ('8e245bc1-bc16-5602-97a4-744afd8b8bc4'::uuid, 'Israel'),  -- Nahariya
    ('afd3f064-2bf5-5d08-b5a7-ea287b5f4c44'::uuid, 'Israel'),  -- Nof Hagalil
    ('e07b7132-9b51-552d-ac38-5a6f32f7be2b'::uuid, 'Israel'),  -- Nordia Jerusalem
    ('4f3c35ae-23d7-5a57-bcab-4fa8603c171c'::uuid, 'Israel'),  -- Ramat Hasharon
    ('ea90d952-b0f7-5edd-9bc9-f75107aace26'::uuid, 'Israel'),  -- SC Dimona
    ('f0953126-1abb-5364-b61b-b968f9f62384'::uuid, 'Israel'),  -- SC Kafr Qasim
    ('2c471dc7-6a4d-5ce4-9a16-533ff6720e25'::uuid, 'Israel'),  -- Shimshon Tel Aviv
    ('dda2e20d-42a1-5ed4-925b-fdd9b002b4b9'::uuid, 'Israel'),  -- Tzeirei Tira
    ('bc34900d-625b-5d07-b6f2-4bd0b5d0036e'::uuid, 'Israel'),  -- Tzeirey Tamra
    ('61cb675b-ec88-5fb7-808a-a76f4695219c'::uuid, 'Italy'),  -- ACF Fiorentina
    ('5b85dc33-1224-5024-9601-66ae7dff5203'::uuid, 'Italy'),  -- AC Milan
    ('24a97c30-26d8-5045-b70d-e3c1b12caeb1'::uuid, 'Italy'),  -- AC Monza
    ('25ecc036-d91f-5b68-8bda-c2f1b9727d67'::uuid, 'Italy'),  -- AlbinoLeffe
    ('545980d4-ba10-5e89-a384-982e08f7c4a3'::uuid, 'Italy'),  -- Alcione Milano
    ('a4287c9f-7211-594a-8a5a-1d48c303c9d3'::uuid, 'Italy'),  -- Arezzo
    ('e08ab5a9-842c-54a3-bb8f-7d50e6eed7b1'::uuid, 'Italy'),  -- Arzignano Valchiampo
    ('69ded41f-b59c-5ef4-8eb8-6f971021c51b'::uuid, 'Italy'),  -- Ascoli
    ('a26833ec-6b5f-5b3b-96d4-c5dfe071b78c'::uuid, 'Italy'),  -- AS Roma
    ('b95e7a67-7bbb-5ac5-b7b3-60e0ea455f40'::uuid, 'Italy'),  -- AS Roma
    ('79a43c45-1249-5d43-a2d0-893c0a3534e1'::uuid, 'Italy'),  -- Atalanta
    ('9088e873-0c87-5541-b008-da2cf319323c'::uuid, 'Italy'),  -- Atalanta BC
    ('3f4224be-f0a8-5bd4-b632-97dea20fe251'::uuid, 'Italy'),  -- Audace Cerignola
    ('ac42851e-f957-5583-abe2-fab061775750'::uuid, 'Italy'),  -- AZ Picerno
    ('b3d36d5a-44fd-518f-9315-92836f2ac941'::uuid, 'Italy'),  -- Bari
    ('713526c1-df37-5b39-9319-e024c3fe3d9d'::uuid, 'Italy'),  -- Barletta
    ('d8c78a91-8a7c-5636-a62c-d2a9221b0b58'::uuid, 'Italy'),  -- Benevento
    ('4d3012ee-d04a-5f59-a498-fc4a396f982b'::uuid, 'Italy'),  -- Bologna
    ('d05096a4-1317-51f3-bb0a-9a1a288c123b'::uuid, 'Italy'),  -- Bologna FC 1909
    ('fa3f97a3-7d72-5d45-acee-44aec69a8c66'::uuid, 'Italy'),  -- Cagliari Calcio
    ('f560f0bf-747f-5767-9ec8-81360689b6b9'::uuid, 'Italy'),  -- Calcio Como 1907 (W)
    ('a3cd1c85-cc81-5407-92f9-cc9789c613ae'::uuid, 'Italy'),  -- Campobasso
    ('44f8b0da-01de-5d53-85c8-2fd55794dbd3'::uuid, 'Italy'),  -- Carpi
    ('b4b0c810-76bd-5fdf-8d04-c962d646307d'::uuid, 'Italy'),  -- Casarano
    ('eb7a1445-8d24-57d3-8875-17487ac14aee'::uuid, 'Italy'),  -- Casertana
    ('f7422682-2bb3-5d49-bd03-1c2178b8b2f6'::uuid, 'Italy'),  -- Catania
    ('7f302d30-72bb-5b8e-8b3f-c011236f53ba'::uuid, 'Italy'),  -- Cavese
    ('bdfe19ad-738d-5218-849a-9a2065701e95'::uuid, 'Italy'),  -- Cesena
    ('1469c842-a4a3-5883-b3f7-004e459b7cea'::uuid, 'Italy'),  -- Cittadella
    ('98fd9e8b-6fb9-5c53-8107-ec1a8aefd4e5'::uuid, 'Italy'),  -- Como 1907
    ('687ea0a7-b029-54eb-a09f-5deb274b323b'::uuid, 'Italy'),  -- Como Women (W)
    ('9e16e3a2-6f4e-56e1-9c09-e8f78e81a7e6'::uuid, 'Italy'),  -- Cosenza
    ('1472a6b7-c10a-5b4f-a06d-bff3abac3f95'::uuid, 'Italy'),  -- Cremonese
    ('e255d108-782d-5fd5-a85d-f495c2fbffb6'::uuid, 'Italy'),  -- Crotone
    ('50cec20d-47f1-5caa-b328-919a326c3090'::uuid, 'Italy'),  -- Desenzano
    ('9d4cdf56-18c1-5c73-841b-7575b987dabe'::uuid, 'Italy'),  -- Dolomiti Bellunesi
    ('f0108cd6-568f-5840-8d2f-2272752b5655'::uuid, 'Italy'),  -- Empoli
    ('431aba7b-d73f-50be-ba07-292fc015611a'::uuid, 'Italy'),  -- FC Internazionale Milano
    ('a731e2a8-bd55-5147-8b90-252fac1a3262'::uuid, 'Italy'),  -- Fiorentina
    ('d936bb2d-6466-574f-b234-931290ed0066'::uuid, 'Italy'),  -- Fiorentina (W)
    ('ac664579-468a-5d2a-81da-c860aa00c76e'::uuid, 'Italy'),  -- Foggia
    ('253fe256-524e-5450-b19d-f64f7088d590'::uuid, 'Italy'),  -- Folgore Caratese
    ('cabd0b95-98db-5a42-a6a5-13de191a006a'::uuid, 'Italy'),  -- Forlì
    ('9ee807cc-89a1-5ac9-b9f8-bba14a751373'::uuid, 'Italy'),  -- Frosinone Calcio
    ('a511af7c-8d7f-55ab-9485-9aa21ed82f0c'::uuid, 'Italy'),  -- Genoa CFC
    ('d762c4e2-539e-5390-ab50-8469747ef2a8'::uuid, 'Italy'),  -- Giana Erminio
    ('b79194b3-449e-5986-8a62-ff1aa3155ce5'::uuid, 'Italy'),  -- Giugliano
    ('fb986115-c375-54ee-aa0c-68abde9ff038'::uuid, 'Italy'),  -- Grosseto
    ('5e3f8511-f838-58fd-b17e-016f8f127434'::uuid, 'Italy'),  -- Gubbio
    ('7740e55a-6739-55a6-901e-0f482674f57b'::uuid, 'Italy'),  -- Guidonia Montecelio
    ('d729f074-6357-5e31-acde-ca0899d1946f'::uuid, 'Italy'),  -- Imperia
    ('a27270bc-87b6-5df8-921b-7285dd690104'::uuid, 'Italy'),  -- Inter
    ('040b2efa-b5d8-5ddb-9421-74239ccba453'::uuid, 'Italy'),  -- Inter U23
    ('3e551989-512c-5ccd-9cfe-1635e19ca48a'::uuid, 'Italy'),  -- Inter (W)
    ('48a6942a-b0f8-53ae-aeaf-d24f33cb8584'::uuid, 'Italy'),  -- Juventus FC
    ('fff3ca96-399a-5f0f-9788-2a6e8611dc81'::uuid, 'Italy'),  -- Juventus (W)
    ('ce2d5b49-e589-52f9-8986-86f7de41ed58'::uuid, 'Italy'),  -- Juve Stabia
    ('f6ac3c99-0ef2-581d-95a0-acb76bc6750a'::uuid, 'Italy'),  -- Juve Stabia
    ('e5d6f8ae-62d8-52cc-b346-ddcf9adaa43b'::uuid, 'Italy'),  -- Latina
    ('2f4aaa89-633b-5364-ae3c-2882a9937ebd'::uuid, 'Italy'),  -- Lazio (W)
    ('73d295b0-b568-5348-a342-9151863bfa43'::uuid, 'Italy'),  -- Lecco
    ('b8d2c2af-7cb2-5793-965d-f1d47a278a21'::uuid, 'Italy'),  -- Livorno
    ('f4bab58b-18e0-5d20-b36c-2b035d1a9068'::uuid, 'Italy'),  -- Lumezzane
    ('448e110d-1fcc-5481-8fd7-9034e3689389'::uuid, 'Italy'),  -- Milan
    ('7e463175-c55e-5c0d-99f4-e8e7f9e1ac48'::uuid, 'Italy'),  -- Milan (W)
    ('1c007c0d-0c77-5b3e-82e8-176605d2f4f0'::uuid, 'Italy'),  -- Monopoli
    ('068af796-b5cd-50f8-97eb-da5337ddbccf'::uuid, 'Italy'),  -- Napoli
    ('689ae7ce-9ec5-5e3a-90ce-b9850f576e79'::uuid, 'Italy'),  -- Napoli
    ('f4e8ba75-d3bf-50e7-a2e5-1d972d153292'::uuid, 'Italy'),  -- Novara
    ('57d404f4-54af-5269-9ffd-dfa7c4d6d041'::uuid, 'Italy'),  -- Ospitaletto
    ('887dc2ab-4d09-555d-845b-b53f774eedb1'::uuid, 'Italy'),  -- Ostia Mare
    ('67a13ebb-c6bc-5738-85e7-61501c5ca401'::uuid, 'Italy'),  -- Palermo
    ('b1255d06-8659-51ef-8c5f-cd3d67d3f640'::uuid, 'Italy'),  -- Parma
    ('c594429f-d0c9-5a1c-b3d7-1e9d6fcf4aaa'::uuid, 'Italy'),  -- Parma Calcio 1913
    ('0627a7ba-c964-51af-8cce-010da8db764a'::uuid, 'Italy'),  -- Parma Calcio 1913 (W)
    ('d04f6bfc-316d-5e84-8ef1-504173eec48d'::uuid, 'Italy'),  -- Pergolettese
    ('ab2ef6c7-a40d-51c0-b005-573f86e63bbb'::uuid, 'Italy'),  -- Perugia
    ('cbeb2564-6de0-5db5-b060-df2bdc86596e'::uuid, 'Italy'),  -- Pescara
    ('98c1b7db-9e74-5202-8c21-8f495a2e92bb'::uuid, 'Italy'),  -- Pianese
    ('c58d6f9b-02e1-5931-8e4f-a8cbd4d976ba'::uuid, 'Italy'),  -- Pineto
    ('54a116d8-7253-54f4-b883-521fdb3084ab'::uuid, 'Italy'),  -- Pisa
    ('79461ffc-3e5d-5aa7-9d28-d60c00b7c189'::uuid, 'Italy'),  -- Pisa
    ('9738d352-59b7-55a1-b73c-845e23ffdc45'::uuid, 'Italy'),  -- Potenza
    ('44749c93-a3bc-5353-811f-a505b8fb1206'::uuid, 'Italy'),  -- Pro Vercelli
    ('3aae1cc3-64a9-5144-8a40-0e9eb9ceef4d'::uuid, 'Italy'),  -- Ravenna
    ('091126d6-a9fc-5a34-b5a1-5c1d2b148a43'::uuid, 'Italy'),  -- Reggiana
    ('dd4e57e0-3179-5b64-8a83-9d5fb1f07815'::uuid, 'Italy'),  -- Renate
    ('c3a5f020-2c5f-5f0f-bf73-5e5b30c70db3'::uuid, 'Italy'),  -- Roma (W)
    ('4440c7b4-7da2-5851-8a0c-a7608ae2c8cf'::uuid, 'Italy'),  -- Salernitana
    ('988948ee-f369-58ff-8f5d-25fe9cd14866'::uuid, 'Italy'),  -- Sambenedettese
    ('298dcfec-0966-548b-bf43-564f5ed02237'::uuid, 'San Marino'),  -- San Marino Academy W
    ('856fac69-b564-57db-9a14-67c5548be218'::uuid, 'Italy'),  -- Sassuolo
    ('89ea5e2e-ffc8-595e-9a0c-2d31c1ee95c1'::uuid, 'Italy'),  -- Sassuolo (W)
    ('f82bb98a-6d28-597a-a592-c57c3ba301ad'::uuid, 'Italy'),  -- Savoia
    ('71d724a8-c71c-58f8-9b76-9249fc4a0b80'::uuid, 'Italy'),  -- Scafatese
    ('9a2fd4ee-94c4-5f5b-b379-b56554290e87'::uuid, 'Italy'),  -- Sorrento
    ('4b4c11f4-c565-5c72-ae76-1142d9162ee2'::uuid, 'Italy'),  -- Spezia
    ('2cccaa86-5a7e-5db7-930c-15cf5859c592'::uuid, 'Italy'),  -- SSC Napoli
    ('1a706c01-5e03-5f1b-8c30-a36353e1cfa2'::uuid, 'Italy'),  -- S.S.D. Napoli Femminile (W)
    ('15982120-cea7-51c2-bcf8-c645c7985de0'::uuid, 'Italy'),  -- SS Lazio
    ('f26d9c57-45eb-52ea-a22b-067c8dcf7692'::uuid, 'Italy'),  -- Südtirol
    ('5799e2f7-ac5d-5e8f-8c7f-3ad1b80464b6'::uuid, 'Italy'),  -- Team Altamura
    ('c6f77d79-15e0-5056-b078-877f5095fd7a'::uuid, 'Italy'),  -- Ternana Femminile (W)
    ('1fff8f37-c23c-53da-ad99-c3b868adfea0'::uuid, 'Italy'),  -- Torino
    ('518ad20d-ad46-58c6-810e-2d7969fb93e5'::uuid, 'Italy'),  -- Torino FC
    ('eef75dc5-b960-552d-90fe-ea8dfe9b7124'::uuid, 'Italy'),  -- Torres
    ('2b088087-3aeb-57c6-94e0-904f748cc94a'::uuid, 'Italy'),  -- Trento
    ('ac0d11de-fce7-506e-943f-031c4edf5310'::uuid, 'Italy'),  -- Treviso
    ('f63450b0-88bc-5079-8272-c83bbcbfdc7d'::uuid, 'Italy'),  -- Udinese Calcio
    ('d1e8bc4d-977e-5393-b2f5-d2bc8526af5f'::uuid, 'Italy'),  -- Union Brescia
    ('71b36862-b9e0-539a-baf3-0acbe359e6b1'::uuid, 'Italy'),  -- US Lecce
    ('de483cf9-c3fa-55e4-b541-399e0300cca4'::uuid, 'Italy'),  -- US Sassuolo Calcio
    ('9ade1fc0-f07d-553a-a764-8c29007fa836'::uuid, 'Italy'),  -- Vado
    ('88e618f0-ca06-5757-b636-0fe93c94a721'::uuid, 'Italy'),  -- Venezia FC
    ('84aabf8d-983b-538e-81f8-af22884b055e'::uuid, 'Italy'),  -- Virtus Entella
    ('ecfeddac-f514-50f5-95cd-2366d19d0435'::uuid, 'Italy'),  -- Virtus Entella
    ('6b7c62f3-cd50-50b7-98cd-23f0b5bffdc2'::uuid, 'Italy'),  -- Vis Pesaro
    ('ba8673aa-dc77-550a-9993-4d656be0a30d'::uuid, 'Japan'),  -- Avispa Fukuoka
    ('1b07e174-54db-5559-bee0-265dfa126c88'::uuid, 'Japan'),  -- Azul Claro Numazu
    ('757200c4-105b-521f-86de-8c3a5276ea69'::uuid, 'Japan'),  -- Cerezo Osaka
    ('9f9460d3-4a01-5ab6-b13f-e6da1bc062ef'::uuid, 'Japan'),  -- Ehime FC
    ('f664fbf1-0881-5fc2-a192-6060e7fbab26'::uuid, 'Japan'),  -- Fagiano Okayama FC
    ('d3595dfe-4bb0-52cd-abb1-bd584cfa75d7'::uuid, 'Japan'),  -- FC Gifu
    ('fd2e9777-04ce-5124-b7ba-4908ac9b7394'::uuid, 'Japan'),  -- FC Osaka
    ('ddcc87a2-8ba0-5f07-9e66-06049df14bb0'::uuid, 'Japan'),  -- FC Ryūkyū
    ('173be241-4893-51b1-b1d1-b2770aed3ad1'::uuid, 'Japan'),  -- FC Tokyo
    ('bc736a75-3f61-5882-8a77-d1453114aede'::uuid, 'Japan'),  -- FC Tokyo
    ('22885882-294d-58d9-bbf5-f5a712c34da9'::uuid, 'Japan'),  -- Fukushima United
    ('50c1f8e1-4888-5ad0-89cf-b67d028bf71a'::uuid, 'Japan'),  -- Fukushima United
    ('c7ae53c6-c52c-5de6-9ecd-d8415d66f615'::uuid, 'Japan'),  -- Gainare Tottori
    ('77c8372b-1f38-5c2b-9467-d5d6e58ddbcd'::uuid, 'Japan'),  -- Gamba Osaka
    ('904151c3-e185-5efd-8604-3e2107da155a'::uuid, 'Japan'),  -- Gamba Osaka
    ('01bb9288-5809-5bca-9010-e8d8378298d8'::uuid, 'Japan'),  -- Giravanz Kitakyushu
    ('b38b4ed3-d226-5ffb-a30f-13b23cf0621c'::uuid, 'Japan'),  -- Giravanz Kitakyushu
    ('5f13326b-3dc6-537f-a319-0def30ab9854'::uuid, 'Japan'),  -- Grulla Morioka
    ('1a969e95-3264-54e6-8bed-f3913a4ffe75'::uuid, 'Japan'),  -- Hokkaido Consadole Sapporo
    ('21d35d8e-87af-5263-ad5e-514c171ab46e'::uuid, 'Japan'),  -- JEF Ladies
    ('447a0afb-d6cb-5bf5-b0a7-d15db0fd91bc'::uuid, 'Japan'),  -- Júbilo Iwata
    ('bdfe98c6-1251-5b26-9eb9-110e780a507f'::uuid, 'Japan'),  -- Kagoshima United
    ('764886dd-8f29-50e0-b214-f559cc126a45'::uuid, 'Japan'),  -- Kamatamare Sanuki
    ('40925ae7-b81e-5f27-8c73-f0a912ca99bc'::uuid, 'Japan'),  -- Kashima Antlers
    ('b9776942-7ca9-5db2-a197-51a628dcc224'::uuid, 'Japan'),  -- Kashima Antlers
    ('9a4c05f3-8362-5f54-a9d3-535f5767d3b5'::uuid, 'Japan'),  -- Kashiwa Reysol
    ('4e212f0e-6eb4-5eaa-8be9-6d80ab197b6f'::uuid, 'Japan'),  -- Kochi United
    ('aac36929-13aa-51a1-8653-13edd324edd6'::uuid, 'Japan'),  -- Kochi United SC
    ('1097e1b3-bb3c-55a6-80ff-90adb976115e'::uuid, 'Japan'),  -- Kyoto Sanga FC
    ('c5ddf7a8-66db-5596-8a52-77ccb3701c21'::uuid, 'Japan'),  -- Kyoto Sanga FC
    ('0cba1172-ae11-52a3-b1be-ffbb3efbea72'::uuid, 'Japan'),  -- Machida Zelvia
    ('684026d1-c91b-5d06-8069-a10b8db1ac4b'::uuid, 'Japan'),  -- Machida Zelvia
    ('76311426-3e12-541f-9e21-9f5a94fc3154'::uuid, 'Japan'),  -- Matsumoto Yamaga
    ('1b887329-f46c-502e-8be1-f68ba2790038'::uuid, 'Japan'),  -- Nagano Parceiro
    ('b1646884-58aa-5e93-979b-ceccdfec8eeb'::uuid, 'Japan'),  -- Nagano Parceiro
    ('2d0f2e7d-cf96-523a-9918-306e35d40add'::uuid, 'Japan'),  -- Nara Club
    ('ffe5008e-576d-5623-bbbf-cb14fed1e153'::uuid, 'Japan'),  -- Nara Club
    ('22167c39-fd31-5875-924c-80172a6f26f8'::uuid, 'Japan'),  -- Osaka
    ('b6529a5b-f931-568b-aa35-08504552ddf8'::uuid, 'Japan'),  -- RB Omiya Ardija
    ('a7ef6173-e710-5720-a366-018608352143'::uuid, 'Japan'),  -- Reilac Shiga
    ('1cc2e958-179e-5521-822c-8ed5e94f3bfc'::uuid, 'Japan'),  -- Renofa Yamaguchi
    ('83d310eb-1603-5f85-b79c-4e4959aad285'::uuid, 'Japan'),  -- Roasso Kumamoto
    ('ab023c21-d481-509a-b561-ba6e463193b8'::uuid, 'Japan'),  -- Ryūkyū
    ('9ad6c32d-75ad-58f4-a087-af25d7a52275'::uuid, 'Japan'),  -- SC Sagamihara
    ('d820fdcb-fd6a-596a-9e75-1317ca43ba25'::uuid, 'Japan'),  -- Thespa Gunma
    ('974df214-0971-5c01-8018-049f7926b005'::uuid, 'Japan'),  -- Tochigi SC
    ('e19e8666-502b-5f25-a94a-b5547f6c12fa'::uuid, 'Japan'),  -- Urawa Red Diamonds
    ('ebef3680-e13f-5010-9f03-4bd0ef2537b4'::uuid, 'Japan'),  -- Urawa Red Diamonds
    ('21374b53-0940-555e-9f23-4d2be0ca5a73'::uuid, 'Japan'),  -- Vanraure Hachinohe
    ('5f8cf5bc-ea15-50c6-a5e3-5857cc9506c5'::uuid, 'Japan'),  -- Vissel Kobe
    ('34923939-f986-5ca6-9d0e-f03df15e55e3'::uuid, 'Japan'),  -- Yokohama F.Marinos
    ('77e0e2a3-38e3-5147-bf25-6c2a57c91fa2'::uuid, 'Japan'),  -- YSCC
    ('291cffbb-cb02-585c-a6bc-648ed2253db8'::uuid, 'Japan'),  -- Zweigen Kanazawa
    ('fe42de14-a4f9-570d-b750-872af75de96d'::uuid, 'Japan'),  -- Zweigen Kanazawa
    ('ab26d9b5-7e38-5248-9766-e396ecc5e028'::uuid, 'Kazakhstan'),  -- Aktobe
    ('4e298b2f-ff83-5398-885e-de79000d0582'::uuid, 'Kazakhstan'),  -- Atyrau
    ('753b0581-9f9e-580c-8c09-e99b4a0b62a8'::uuid, 'Kazakhstan'),  -- FC Astana
    ('28189f1f-d17d-583d-976a-b66deff0957d'::uuid, 'Kazakhstan'),  -- FC Yelimay
    ('7e472fd0-c3ff-5a48-9afb-40cdf2025379'::uuid, 'Kazakhstan'),  -- Irtysh Pavlodar
    ('83916f9e-ad68-596c-8b77-8eba1d8f9110'::uuid, 'Kazakhstan'),  -- Kairat Almaty
    ('97ee5e30-7e66-5c39-a4d1-88d0a9f308f1'::uuid, 'Kazakhstan'),  -- Okzhetpes Kokshetau
    ('51d3fbe4-8110-5723-8acc-755b082302bb'::uuid, 'Kazakhstan'),  -- Tobol Kostanay
    ('68f528d7-8986-5d0a-b029-988d958123ff'::uuid, 'Kazakhstan'),  -- Zhetysu Taldykorgan
    ('800d3875-b22e-562d-8197-a14b5ae4c999'::uuid, 'Kuwait'),  -- Al-Jahra
    ('a1d0812c-318c-5a3f-b097-7f4dec9764aa'::uuid, 'Kuwait'),  -- Al Nasr
    ('ed3a6109-cdf0-5a71-a71e-502b9401f642'::uuid, 'Kuwait'),  -- Al-Salibikhaet
    ('2e10f226-181d-5907-90fd-b67d25811960'::uuid, 'Kuwait'),  -- Kuwait SC
    ('4690f356-4115-5671-a9d9-8543a1159f61'::uuid, 'Laos'),  -- BIS
    ('c16dd2e8-a573-58af-b2ef-ea989e547f75'::uuid, 'Laos'),  -- Champasak Avenir
    ('9b615896-b244-5008-b183-51ca59a3c600'::uuid, 'Laos'),  -- Chanthabouly
    ('41cb88aa-e144-5500-b5e1-1fee64954f97'::uuid, 'Laos'),  -- Ezra
    ('e52abc01-506e-5dea-b6fa-6f4fcbd33c4e'::uuid, 'Laos'),  -- GB FC
    ('267e93e0-c4c1-5d7d-8a65-1e5ea9e3faa9'::uuid, 'Laos'),  -- Lao Army FC
    ('4dad65ac-1731-53e1-a55f-441f957e20b2'::uuid, 'Laos'),  -- Luang Prabang United
    ('74d059fc-83d9-5e10-852f-fa57ed026083'::uuid, 'Laos'),  -- Namtha United
    ('e1bcd36b-4316-5566-b703-bff8f1c99160'::uuid, 'Laos'),  -- Oudomxay Entremets
    ('c5f23242-e36b-512f-8424-a662510bf244'::uuid, 'Laos'),  -- Salavan United
    ('7ef0836d-1f9e-5d3a-81d8-ef493800511c'::uuid, 'Laos'),  -- Savannakhet
    ('b1115f6c-505b-58b0-8a4c-c93109981c11'::uuid, 'Latvia'),  -- Auda
    ('cd3e0d1e-e37e-5ef4-9b6e-f661ef114ba4'::uuid, 'Latvia'),  -- Auda
    ('577909de-d003-5507-94a8-6b07c00604f7'::uuid, 'Latvia'),  -- Daugavpils
    ('cb2f4448-c992-5c51-90f1-593c69fa6131'::uuid, 'Latvia'),  -- FK Jelgava
    ('fdb99235-8d21-592f-83e1-ea47c8e833d4'::uuid, 'Latvia'),  -- FK Liepāja
    ('34c2c2be-f809-59a7-b341-bf2914d8d2a3'::uuid, 'Latvia'),  -- FK Tukums 2000
    ('b2201ab6-8aa5-5449-91ae-4351a6188666'::uuid, 'Latvia'),  -- Grobiņa
    ('f886e7d8-485e-53bf-892e-11a689d10c53'::uuid, 'Latvia'),  -- Grobiņa
    ('030c6799-c046-5d0b-b674-bc75a8e3974c'::uuid, 'Latvia'),  -- Jelgava
    ('cdc78605-b434-579c-880d-d7901b93789b'::uuid, 'Latvia'),  -- Liepāja
    ('6ae84004-b0d6-5fef-ab79-2c6fe82e7693'::uuid, 'Latvia'),  -- Ogre United
    ('5a64c6b9-a3df-5e4e-bc35-b914ddec16ea'::uuid, 'Latvia'),  -- RFS
    ('b4d7b103-318b-5831-b2d2-63a60d957b96'::uuid, 'Latvia'),  -- RFS
    ('e792b01a-88f8-5985-8d6c-c99f43da53f8'::uuid, 'Latvia'),  -- Riga FC
    ('fe9768c0-5a16-5ead-bee9-d0059e9146fe'::uuid, 'Latvia'),  -- Riga FC
    ('a93d74d1-c39d-541f-904c-301bbd44cd87'::uuid, 'Latvia'),  -- SK Super Nova
    ('52704189-66b4-5857-aa89-8c80fbb9f418'::uuid, 'Latvia'),  -- Super Nova
    ('d67c49cd-95be-572f-8c24-1551b7b1a38c'::uuid, 'Latvia'),  -- Tukums
    ('dfde8383-e8ac-56c3-a2d7-bc16153f2c65'::uuid, 'Lesotho'),  -- Bantu
    ('c786e3d9-6742-5302-8940-acf3812a45f9'::uuid, 'Lesotho'),  -- Defence Force
    ('a77ef8bf-0401-5b67-9a75-824d76b536ec'::uuid, 'Lesotho'),  -- LCS
    ('76bef899-759a-577b-8cf6-80418d398f7e'::uuid, 'Lesotho'),  -- Lifofane
    ('c9db3dd4-e9f5-5a73-8b2c-7a89a1029a16'::uuid, 'Lesotho'),  -- Lijabatho
    ('69f7529d-9a97-564b-8e7f-b833e7e0edfe'::uuid, 'Lesotho'),  -- Linare
    ('0e5ee31f-fbbd-51b6-841c-fd8e8edc60ab'::uuid, 'Lesotho'),  -- Lioli
    ('19edc8b7-d96d-52ef-8e85-0415bf5423e0'::uuid, 'Lesotho'),  -- LMPS
    ('66cc52dd-f2e7-57de-a239-b335b8e9bf77'::uuid, 'Lesotho'),  -- LU FC
    ('5575c793-e3a5-5193-bfe3-ca8096438703'::uuid, 'Lesotho'),  -- Machokha
    ('2568a52e-7e3b-57cc-9386-af095652ab43'::uuid, 'Lesotho'),  -- Majantja
    ('ec95adc7-88a3-5f58-b605-de23331e8614'::uuid, 'Lesotho'),  -- Manonyane
    ('2619cbc3-437f-5db2-8571-a70e4a3f8919'::uuid, 'Lesotho'),  -- Matlama
    ('edb160e5-8532-581f-ba90-73622995f048'::uuid, 'Lesotho'),  -- Members
    ('5a0e61d7-4ca3-5e09-8a19-ea2539ebb058'::uuid, 'Lesotho'),  -- Mzamane
    ('e82d4529-e040-5eec-a887-ecc4578b3124'::uuid, 'Lesotho'),  -- Villa
    ('a7d3c2f2-0ea8-5188-ac5d-8f5da4182497'::uuid, 'Libya'),  -- Al Ahly Benghazi
    ('d77fbd19-b3d5-50cf-bf01-b34362ff6383'::uuid, 'Libya'),  -- Al Hilal Benghazi
    ('ba90eab5-c0bb-5173-acb1-33717c6cc860'::uuid, 'Libya'),  -- Al Malaab El Libby
    ('79571506-cb11-5d17-9374-5a06e866ff49'::uuid, 'Libya'),  -- Al Taawun
    ('9f7cdbd1-9839-5fa9-96e5-05600942bf54'::uuid, 'Libya'),  -- Khaleej Sirte
    ('d037b064-688a-55b1-9ffc-53b8a1aa8b9e'::uuid, 'Lithuania'),  -- Sūduva
    ('a7ad5144-a4ea-5612-a229-00875b4ac4e1'::uuid, 'Lithuania'),  -- Žalgiris Vilnius
    ('dcb520c1-0e04-5d7e-b5b8-0ca60be0c6ff'::uuid, 'Luxembourg'),  -- FC Wiltz 71
    ('b3ed039c-a4c9-5bbc-a8a7-d07cb1bb9847'::uuid, 'Luxembourg'),  -- Una Strassen
    ('97156a42-b360-59ff-93fb-0beead5bf8dc'::uuid, 'Malawi'),  -- Big Bullets
    ('33ef24a6-4eda-54ab-b7d2-c7dc0263e83e'::uuid, 'Malawi'),  -- Chitipa United
    ('5f367e46-2f25-54de-b189-e7e44b8a4050'::uuid, 'Malawi'),  -- Civo Utd
    ('42af3f77-da2a-5946-abd5-062d0420bee6'::uuid, 'Malawi'),  -- Dedza Dynamos
    ('29e20f68-f171-5b0a-8b5b-8113d5eeef91'::uuid, 'Malawi'),  -- Ekhaya
    ('ecdaafe9-7185-51cb-9a99-425ea14376e3'::uuid, 'Malawi'),  -- MAFCO
    ('994dfd71-8150-53f4-a692-6929e8f0dab4'::uuid, 'Malawi'),  -- Mighty Wanderers
    ('b98d310c-a440-5c25-836a-71a9bd73f6e2'::uuid, 'Malawi'),  -- Red Lions
    ('5156ab6a-6488-5098-bd3c-fc2363e82c92'::uuid, 'Malawi'),  -- Silver Strikers
    ('18fd6e65-5a7b-577f-b4d6-785c249a4c5b'::uuid, 'Malaysia'),  -- Johor DT
    ('7c9e05a4-2278-5b98-945a-23356db806a6'::uuid, 'Malaysia'),  -- Kuala Lumpur City
    ('9b071344-4016-50f5-89ad-c8e48e883335'::uuid, 'Mexico'),  -- Alacranes de Durango
    ('b5eb3f38-4f02-589c-8f19-e7601eb90072'::uuid, 'Mexico'),  -- Alebrijes Oaxaca
    ('4eee20e1-7398-59fb-b08a-e81e30c324bf'::uuid, 'Mexico'),  -- Atlante
    ('0d165c06-944a-5d42-8011-05462aff0258'::uuid, 'Mexico'),  -- Atlante (W)
    ('a990e04f-4fcc-59d7-a61c-c06fe9cd8484'::uuid, 'Mexico'),  -- Atlas
    ('31e55fc2-cd6e-56f2-a252-b3dc62f88754'::uuid, 'Mexico'),  -- Atlas (W)
    ('c0b6163e-7dfc-5d76-8af5-8188f377a5c4'::uuid, 'Mexico'),  -- Atlético de San Luis
    ('41662c75-0238-50a8-abe0-55ec8bec6feb'::uuid, 'Mexico'),  -- Atlético de San Luis (W)
    ('ff0e4abb-bafa-59c3-868c-4a8641de732c'::uuid, 'Mexico'),  -- Atlético La Paz
    ('df737933-dd8a-5a9b-8291-0c60c040f575'::uuid, 'Mexico'),  -- Atlético Morelia
    ('c28304fc-3304-565b-a531-58a9967bcce2'::uuid, 'Mexico'),  -- Cancún FC
    ('d4c10cf7-7455-547d-b1e9-7c64252d6d5a'::uuid, 'Mexico'),  -- CF América (W)
    ('8355bd82-153c-5077-bcaf-bf6465587c0f'::uuid, 'Mexico'),  -- Chivas (W)
    ('e4f79213-4e29-5a4c-ae26-cc665c7eef37'::uuid, 'Mexico'),  -- Club America W
    ('dc8ba8d3-ad76-51fc-8400-5f05096a17c1'::uuid, 'Mexico'),  -- Club León (W)
    ('de16342e-6e45-57b9-9d6e-f5d87ad36a76'::uuid, 'Mexico'),  -- Club Tijuana (W)
    ('6baeab69-ac51-5adb-a1e4-0c9078397093'::uuid, 'Mexico'),  -- Cruz Azul
    ('d1b373ee-5cea-5171-951e-6715a86a337d'::uuid, 'Mexico'),  -- Cruz Azul
    ('7792fe0f-704b-502b-836a-887b12ba7754'::uuid, 'Mexico'),  -- Cruz Azul (W)
    ('50c9e238-a371-5076-a6fd-17d98ab3c01a'::uuid, 'Mexico'),  -- FC Juárez
    ('20ef5abc-12b7-53db-801d-1b864df9c5f3'::uuid, 'Mexico'),  -- FC Juárez (W)
    ('3087686c-f4d8-5281-bf20-1fcfa6c14b96'::uuid, 'Mexico'),  -- Guadalajara Chivas
    ('8e6d0350-ff54-5b26-9ed6-cf5169417242'::uuid, 'Mexico'),  -- Guadalajara Chivas W
    ('16e65fab-10af-508a-99d8-ff9ca99a2e81'::uuid, 'Mexico'),  -- León
    ('4ac79608-873a-507d-89d5-a6d5319c9742'::uuid, 'Mexico'),  -- Leones Negros
    ('fa5f69b3-f5a2-560b-9ccb-ab149ab0beba'::uuid, 'Mexico'),  -- Monterrey (W)
    ('53068084-ac67-5e9d-8911-23faf87b304d'::uuid, 'Mexico'),  -- Monterrey W
    ('15de37fd-740d-5885-944a-4d09e2457442'::uuid, 'Mexico'),  -- Necaxa (W)
    ('7c2fefab-1c2a-56ef-893f-938b20ae3609'::uuid, 'Mexico'),  -- Pachuca (W)
    ('7808c973-6f21-56fd-bbbd-416d35453eac'::uuid, 'Mexico'),  -- Piratas
    ('c200512b-3700-51fa-b733-d3b1e20e7edc'::uuid, 'Mexico'),  -- Puebla
    ('bdde1680-fe2b-522e-8bfe-5318f3659916'::uuid, 'Mexico'),  -- Puebla (W)
    ('614c898b-5be7-58e8-8279-dd9d04ac9c76'::uuid, 'Mexico'),  -- Pumas
    ('a1c1e4ca-21b2-54c7-9676-30bd1928de95'::uuid, 'Mexico'),  -- Pumas
    ('3450b2d3-28dd-505f-ab84-62a95f1392a3'::uuid, 'Mexico'),  -- Pumas (W)
    ('70fa58ee-b188-555f-8d67-0bdb4f2d08e2'::uuid, 'Mexico'),  -- Querétaro FC
    ('14eefe55-6694-5b5c-b40a-aeaf6f5660f6'::uuid, 'Mexico'),  -- Querétaro (W)
    ('1179bfe7-0b2b-59ca-8bf2-eab9bf6c12f0'::uuid, 'Mexico'),  -- Santos Laguna
    ('74d0ac40-0e4b-511e-80d7-0ae0588afbda'::uuid, 'Mexico'),  -- Santos Laguna (W)
    ('fa3a0b17-bf8d-5a8c-84f3-26571d660a4c'::uuid, 'Mexico'),  -- Tapatío
    ('0157285f-e8b0-59b3-8f66-a6961df30336'::uuid, 'Mexico'),  -- Tigres
    ('9546b27e-1a54-5042-ab4f-755827d41791'::uuid, 'Mexico'),  -- Tigres
    ('2852240b-a9d0-56f4-a5de-9e0dc00a4e12'::uuid, 'Mexico'),  -- Tigres (W)
    ('64989d73-30c7-52b9-b75b-c502ae02bd27'::uuid, 'Mexico'),  -- Tijuana
    ('7f7c16d6-bbcc-517e-8249-8a12fa2dd86c'::uuid, 'Mexico'),  -- Tlaxcala FC
    ('c155bf05-1ac3-5b24-a1f8-269d45112dea'::uuid, 'Mexico'),  -- Toluca
    ('d034e688-933a-538d-86a6-138f152ea8b4'::uuid, 'Mexico'),  -- Toluca
    ('022d2aaa-ec66-5476-9b50-354d4cd9ab51'::uuid, 'Mexico'),  -- Toluca (W)
    ('708f89eb-9056-546a-96e3-135623a0e997'::uuid, 'Mexico'),  -- UNAM Pumas W
    ('7069894d-e24c-5769-a864-c302c58b5e06'::uuid, 'Mexico'),  -- Venados FC
    ('48fc2dee-a7a4-5e58-8fea-7b0564a796aa'::uuid, 'Moldova'),  -- CS Petrocub
    ('a1e45dee-aab1-5c11-8aa0-7d1f8068f3d3'::uuid, 'Moldova'),  -- Dacia Buiucani
    ('75b53177-14e7-5abd-9a6e-1795af0e17da'::uuid, 'Moldova'),  -- FC Bălți
    ('9c18f781-b9f2-5e1d-a900-ee1055168815'::uuid, 'Moldova'),  -- FC Sheriff
    ('e9c1cc6d-90bd-5730-81f2-ad5b17a1e87b'::uuid, 'Moldova'),  -- Real Sireți
    ('ae4041dc-fd71-562d-9fb2-06cbde208334'::uuid, 'Moldova'),  -- Zimbru
    ('553ade6d-6415-5b3d-a5b1-40f8c2196ec8'::uuid, 'Montenegro'),  -- Budućnost Podgorica
    ('518ccd82-7786-5b24-9000-e0a7dd746ae4'::uuid, 'Montenegro'),  -- Dečić Tuzi
    ('ca1dce01-6c95-56fd-ba0e-3a6362278d35'::uuid, 'Montenegro'),  -- FK Arsenal Tivat
    ('18ee1b9d-0630-52b3-a3a9-520c2e30f2e5'::uuid, 'Montenegro'),  -- FK Bokelj
    ('8892a075-db56-5a4a-a82c-aa6792e0a251'::uuid, 'Montenegro'),  -- Otrant
    ('4b8728cd-f6e8-5d3e-94af-d5c8b667cfa5'::uuid, 'Montenegro'),  -- Petrovac
    ('4354aadc-6334-5d8a-ae00-f5d479e25eb6'::uuid, 'Montenegro'),  -- Sutjeska
    ('bb5fde5d-3192-54fc-af6a-acf7ab1502d5'::uuid, 'Morocco'),  -- Chabab Atlas Khenifra
    ('ee90be53-30da-53dc-8476-4ef2e43c225d'::uuid, 'Morocco'),  -- Chabab Benguerir
    ('ae7dffa2-51a3-504c-a741-bf43fd270fe4'::uuid, 'Morocco'),  -- CODM Meknès
    ('96823f14-d8d2-5f2e-9f83-2cf3ece65816'::uuid, 'Morocco'),  -- Dcheira
    ('9d1da384-2288-5c20-92f4-99e42447dcd5'::uuid, 'Morocco'),  -- Difaâ El Jadida
    ('d972903e-41aa-5ed0-8970-6897ee152c30'::uuid, 'Morocco'),  -- FAR Rabat
    ('671fd062-a802-5c7d-99a5-5847613305c3'::uuid, 'Morocco'),  -- FUS Rabat
    ('96d68846-c78f-5e30-94db-60d5e8f046d2'::uuid, 'Morocco'),  -- Hassania Agadir
    ('020fde36-ac3a-5197-9b14-dd247e36d460'::uuid, 'Morocco'),  -- Ittihad Tanger
    ('7c69539e-a379-5749-9074-a97cc32ee6c5'::uuid, 'Morocco'),  -- Jeunesse Massira
    ('64f9cef8-2a77-5dc3-9c5d-23e6a5960b51'::uuid, 'Morocco'),  -- Jeunesse Sportive Soualem
    ('c8d156d0-7932-533b-9da3-78a4dc37c3ca'::uuid, 'Morocco'),  -- KACM
    ('8438b70c-c61d-582e-a578-5e2d716c7def'::uuid, 'Morocco'),  -- MAS Fès
    ('a1515c91-6a11-5b9a-ad2a-fb26a43d0dac'::uuid, 'Morocco'),  -- MAT Tetouan
    ('e2783ba2-a379-5fbb-b143-d0020109100f'::uuid, 'Morocco'),  -- Olympique de Safi
    ('89d028dd-e2e7-50ca-ba44-f4b459bb86c7'::uuid, 'Morocco'),  -- Raja Casablanca
    ('252e71fb-439a-5320-8c11-2dd300c18d00'::uuid, 'Morocco'),  -- Renaissance Club Zemamra
    ('99ef38be-bdb7-575e-97b1-b02942d2cc9f'::uuid, 'Morocco'),  -- RS Berkane
    ('fc8d7b32-bdc1-595d-b012-42381fb6eb4b'::uuid, 'Morocco'),  -- Union Touarga Sport
    ('b63b1217-a65a-5a73-8199-77e8fe713374'::uuid, 'Morocco'),  -- US Amal Tiznit
    ('f358928d-2705-5139-84ae-2ccd4237947f'::uuid, 'Morocco'),  -- US Boujaad
    ('8309e5c0-0854-5a3b-92d4-92990cd079c4'::uuid, 'Morocco'),  -- USM Oujda
    ('f1e1a0f4-004c-5c23-94cc-38795319f3c1'::uuid, 'Morocco'),  -- Wydad Casablanca
    ('f233644f-104c-530d-98fc-acc85ea84975'::uuid, 'Netherlands'),  -- ADO Den Haag
    ('fbd85b6a-e30a-5ddf-bc24-62f4e2c07a9c'::uuid, 'Netherlands'),  -- ADO Den Haag
    ('6d60f4c2-6ed0-5393-9c80-3433d3f91cbc'::uuid, 'Netherlands'),  -- AFC Ajax
    ('116b3a6d-94af-51ea-81d7-160688017ca2'::uuid, 'Netherlands'),  -- Ajax II
    ('8ac201b7-11be-5df3-8b80-bdf1cff9fce5'::uuid, 'Netherlands'),  -- Ajax (W)
    ('921f6662-2058-5506-bec9-a9cfe1fe9b41'::uuid, 'Netherlands'),  -- AZ
    ('0de617e3-2e16-5c52-86e0-042ad58f9044'::uuid, 'Netherlands'),  -- AZ Alkmaar
    ('c69f7a56-3500-531b-84fc-2f4a7fb9d061'::uuid, 'Netherlands'),  -- AZ Alkmaar
    ('bb6bb092-8320-57b3-a9e8-360e006de54b'::uuid, 'Netherlands'),  -- AZ II
    ('7b878689-bdbf-52bb-84d4-5498901aa9d9'::uuid, 'Netherlands'),  -- Barendrecht
    ('60e38ec9-713e-5875-b9c2-1316e308f473'::uuid, 'Netherlands'),  -- Cambuur
    ('8ce05912-7527-5c4b-8d77-eee621fc7b1d'::uuid, 'Netherlands'),  -- De Graafschap
    ('f0eef48a-87dc-5d85-aafd-590cb845cf7e'::uuid, 'Netherlands'),  -- De Graafschap (W)
    ('af79e5ed-0f1b-53c4-b266-e9418adf6300'::uuid, 'Netherlands'),  -- Den Bosch
    ('60c6f235-58c0-56c2-af17-54cc1d4c7827'::uuid, 'Netherlands'),  -- Den Haag
    ('7933d5a2-12ba-502f-9c04-1cc2b676ba4f'::uuid, 'Netherlands'),  -- FC Den Bosch
    ('2bf999ab-209d-5551-be77-6c5fb17119aa'::uuid, 'Netherlands'),  -- FC Groningen
    ('71d74303-3a50-549f-8f4b-b29c0b2ddbda'::uuid, 'Netherlands'),  -- FC Twente
    ('ece0eec5-22e5-52c1-99a6-d1a846d818bb'::uuid, 'Netherlands'),  -- FC Twente
    ('fb1ec95d-faf3-506d-8de9-ba71b30331a2'::uuid, 'Netherlands'),  -- FC Twente '65
    ('00772feb-5ea1-5f5a-b154-53d7f02e43d3'::uuid, 'Netherlands'),  -- FC Utrecht
    ('1639d07d-37eb-577b-a1e2-fb0d27960625'::uuid, 'Netherlands'),  -- FC Utrecht
    ('9e919adf-a003-5cf6-907a-8c9d08f92c7d'::uuid, 'Netherlands'),  -- Feyenoord
    ('d202d3f4-6228-5354-966b-4660e199cad5'::uuid, 'Netherlands'),  -- Feyenoord Rotterdam
    ('e8741c4f-cc85-51e3-99ba-643985087a51'::uuid, 'Netherlands'),  -- Feyenoord (W)
    ('b3732a26-662b-50b1-b8af-867ccb0e91bd'::uuid, 'Netherlands'),  -- Fortuna Sittard
    ('db82f19f-9fd9-5dd4-bf59-19c0c07f07b0'::uuid, 'Netherlands'),  -- Fortuna Sittard
    ('28757fa9-f7fb-5234-a2b7-46fa42c5ce95'::uuid, 'Netherlands'),  -- Go Ahead Eagles
    ('8142089d-11b8-5328-9ef7-bad4e0ad12b4'::uuid, 'Netherlands'),  -- Go Ahead Eagles
    ('a9c37278-1076-52b1-8ed7-72afa718cd76'::uuid, 'Netherlands'),  -- Helmond Sport
    ('284d7500-f0b7-5305-a6bd-24286bcd2528'::uuid, 'Netherlands'),  -- Heracles
    ('6aebdab9-cc03-5958-9901-1e7d71ba0ac6'::uuid, 'Netherlands'),  -- Jong Almere City FC
    ('80ba52da-08d1-554d-8498-69248f7d43c8'::uuid, 'Netherlands'),  -- Jong AZ Alkmaar
    ('ea006875-3d00-5e92-b77d-0610b3b6adfd'::uuid, 'Netherlands'),  -- Jong PSV
    ('b15e08a0-2b66-553b-819c-c7d65edb661f'::uuid, 'Netherlands'),  -- Jong Sparta Rotterdam
    ('8403ab63-74c9-5eb6-b646-216542b03552'::uuid, 'Netherlands'),  -- MVV Maastricht
    ('8ba2187c-30c2-5209-8ecd-47006ea61877'::uuid, 'Netherlands'),  -- NAC Breda
    ('d35dc421-5f54-5ef0-90c6-e68fdd4c9bdf'::uuid, 'Netherlands'),  -- NEC
    ('2fa00bef-ceed-55ec-8369-78f51ab4e920'::uuid, 'Netherlands'),  -- NEC Nijmegen
    ('0c53746a-3d73-55b6-8d34-05388d5d5e00'::uuid, 'Netherlands'),  -- PEC Zwolle
    ('0dc7fbb6-394a-52fc-b516-80c7d2f61142'::uuid, 'Netherlands'),  -- PEC Zwolle
    ('83e3d1fc-283c-5066-9c33-be1a28c83a70'::uuid, 'Netherlands'),  -- PSV
    ('c7c44651-5cf0-57e2-904a-dfbea89372ae'::uuid, 'Netherlands'),  -- PSV (W)
    ('1d29bbd3-bf70-5d1e-8bb9-cc4bf91229ac'::uuid, 'Netherlands'),  -- RKAV Volendam
    ('0072ef46-c2aa-5031-bfb6-d8c40e0cddc9'::uuid, 'Netherlands'),  -- RKC Waalwijk
    ('fc0adfa6-a0be-58a5-967f-9cf45218ed04'::uuid, 'Netherlands'),  -- Roda JC
    ('a0b2dd2d-df96-5715-810e-fd4b79217555'::uuid, 'Netherlands'),  -- Roda JC Kerkrade
    ('370192d9-9f5d-5ee9-88ec-67a185e57a78'::uuid, 'Netherlands'),  -- SBV Excelsior
    ('7ef3fc77-4850-5cba-b522-cc412fcb0523'::uuid, 'Netherlands'),  -- SC Cambuur-Leeuwarden
    ('b5e48ad7-05ff-5460-bfb3-24665b6509c8'::uuid, 'Netherlands'),  -- SC Heerenveen
    ('c9736cd0-4b4b-580d-b781-bace917a4b40'::uuid, 'Netherlands'),  -- SC Heerenveen
    ('b9cef416-da3a-5f75-8178-a67323ab22fa'::uuid, 'Netherlands'),  -- Sparta Rotterdam
    ('f03361e4-0f87-590b-8f64-0dedba1ecbd1'::uuid, 'Netherlands'),  -- Sparta Rotterdam
    ('bbf0b86b-3f95-5699-be63-90e744758faa'::uuid, 'Netherlands'),  -- Telstar 1963
    ('5d2d606c-c5a5-54c9-8497-c28a78754cf1'::uuid, 'Netherlands'),  -- TOP Oss
    ('afb4a9c2-0d50-51c6-a1c1-c85f2d7b6eb1'::uuid, 'Netherlands'),  -- TOP Oss
    ('153aabd0-9cf9-56be-acf6-a4392c914709'::uuid, 'Netherlands'),  -- Utrecht
    ('2a73247e-079b-5907-8e29-722122fee958'::uuid, 'Netherlands'),  -- Utrecht II
    ('834ef06a-de26-55db-83ba-05978a97b55b'::uuid, 'Netherlands'),  -- VVV
    ('92fff95e-3ad8-5b47-8168-71c32d28814a'::uuid, 'Netherlands'),  -- Willem II
    ('59da1487-1561-5f39-b1e6-e19c51b42df2'::uuid, 'Netherlands'),  -- Willem II Tilburg
    ('6986e1b1-d0bf-5d6a-9220-631b1925a98a'::uuid, 'New Zealand'),  -- Auckland City FC
    ('82defa1a-3eb3-5bdc-a523-992d670f4528'::uuid, 'New Zealand'),  -- Auckland United FC
    ('5342be15-bdda-5056-8cc2-505c0a52b6e0'::uuid, 'New Zealand'),  -- Birkenhead United
    ('eefce816-d925-5002-b0e5-29d525f1f75e'::uuid, 'New Zealand'),  -- Cashmere Technical
    ('71249ce8-ad43-5f3e-8a31-b1f9f4af79c4'::uuid, 'New Zealand'),  -- Eastern Suburbs AFC
    ('bfde7f2f-28b9-5890-b2c8-f137ba4ba964'::uuid, 'New Zealand'),  -- Ferrymead Bays
    ('3bfb192d-4d9c-5ddc-9a84-63f9cd89b066'::uuid, 'New Zealand'),  -- Miramar Rangers
    ('df05fbf5-839f-5703-ad46-78b67b7ce2c7'::uuid, 'New Zealand'),  -- Napier City Rovers
    ('19281deb-4693-5559-a519-86bd8e6effa9'::uuid, 'New Zealand'),  -- Wellington Olympic
    ('a62ebf5e-06b7-5fb8-a437-7a19f1084c09'::uuid, 'New Zealand'),  -- Wellington Phoenix B
    ('0bf0eeb3-fe77-5367-b0e5-d2c6d162eef9'::uuid, 'Nigeria'),  -- Enyimba
    ('60aeabc6-243f-5a6b-8c4e-af489d758bee'::uuid, 'Nigeria'),  -- Ikorodu City
    ('f478a1e1-ba07-51f6-a48f-97738c96cc6b'::uuid, 'Nigeria'),  -- Katsina Utd
    ('fd72161d-c685-551d-bf95-b60f68fcf1c5'::uuid, 'Nigeria'),  -- Rangers Int'l
    ('b090743d-c247-50c9-ac2d-03b1765c8f76'::uuid, 'Nigeria'),  -- Shooting
    ('1f8a855f-d7fb-5e08-9f15-b1067a9e13ae'::uuid, 'Nigeria'),  -- Warri Wolves
    ('ea02e34f-fd5f-59ea-921e-618f3462bb65'::uuid, 'Northern Ireland'),  -- Limavady
    ('f26c4e49-9a82-5529-ba08-8016ae138102'::uuid, 'North Macedonia'),  -- Arsimi
    ('d9b32326-a258-550b-b1ff-aae213ac7a8a'::uuid, 'North Macedonia'),  -- Bashkimi
    ('f74572c4-5d43-5d8a-a5a3-2bbcfac708c3'::uuid, 'North Macedonia'),  -- FK Bregalnica Štip
    ('de3e1434-fba4-542f-acc6-56022c78eac2'::uuid, 'North Macedonia'),  -- FK Sileks
    ('ea246f5f-fb3a-596b-ad06-1365ef10cd69'::uuid, 'North Macedonia'),  -- FK Skopje
    ('820dd4f6-9d2b-55ba-b8f5-a8d9097d7147'::uuid, 'North Macedonia'),  -- FK Struga
    ('e16f3889-b145-5b08-97c4-b33686b229fa'::uuid, 'North Macedonia'),  -- FK Vardar Skopje
    ('df0dabee-f0e7-5949-ab84-941109cbff1b'::uuid, 'North Macedonia'),  -- GFK Tikves Kavadarci
    ('9ee60a22-3679-588f-8b81-4fd5653daf5f'::uuid, 'North Macedonia'),  -- KF Shkendija
    ('7bc1238e-0ca1-5525-b98c-ad874fc84465'::uuid, 'North Macedonia'),  -- Shkendija Haracine
    ('076aedd9-c6f8-58de-b5fc-b8c46ffaacb5'::uuid, 'Norway'),  -- Aalesund (W)
    ('a72e6156-2314-5951-8d97-e55aa136e5b6'::uuid, 'Norway'),  -- Alta
    ('68192f7e-c033-5ad6-8906-90aaece6913d'::uuid, 'Norway'),  -- Arendal Fotball
    ('ed77f2ab-ce21-5b88-895a-3b3f59e39c2a'::uuid, 'Norway'),  -- Arna-Bjørnar (W)
    ('2574a99b-9128-57f4-8e6a-cda4eabba39b'::uuid, 'Norway'),  -- Åsane
    ('200e355b-30a4-5960-b9ad-13a3bbdd827e'::uuid, 'Norway'),  -- Asker
    ('d32cbdab-a5bf-5f4c-8686-a17a8890a3f3'::uuid, 'Norway'),  -- Askøy
    ('93ac9e7b-ac41-57b2-a1ce-8534cbb34fcd'::uuid, 'Norway'),  -- Austevoll
    ('e38a0bf1-29ba-5f10-b3e5-48d048df9568'::uuid, 'Norway'),  -- Bærum
    ('b4c6bdb9-2ff9-52dd-bc26-3152a847610c'::uuid, 'Norway'),  -- Bjarg
    ('e505e5ef-d981-521b-b8bd-21e3bf845c84'::uuid, 'Norway'),  -- Bjørkelangen
    ('149eb4e0-b9f1-5714-879f-8cc310fe4ef3'::uuid, 'Norway'),  -- Bodø/Glimt
    ('59a290bb-b01e-5f6e-a17d-4934039aa509'::uuid, 'Norway'),  -- Bodø/Glimt
    ('0717af65-7c37-5ea2-893c-688cc0391d38'::uuid, 'Norway'),  -- Bodø/Glimt (W)
    ('d9dbf7b0-5499-50c1-813a-0b0f1aa0be0e'::uuid, 'Norway'),  -- Bossekop
    ('345da93a-fbd9-5d8d-ac79-760eff06a2ad'::uuid, 'Norway'),  -- Brann (W)
    ('4eeabea9-a45d-5ea3-9009-81e4518be94b'::uuid, 'Norway'),  -- Brattvåg
    ('dc9bec23-d37c-5429-a727-93b2026f96f0'::uuid, 'Norway'),  -- Brumunddal
    ('6b8838e3-1649-5511-a816-1140eae7c924'::uuid, 'Norway'),  -- Bryne
    ('e35f9272-4c22-56d5-9e24-58d68083c49f'::uuid, 'Norway'),  -- Byåsen
    ('59d7f307-7b69-569f-a230-0cc2a86c3224'::uuid, 'Norway'),  -- Djerv 1919
    ('fb1bbf98-61d9-5692-8903-93decfd1493b'::uuid, 'Norway'),  -- Drøbak/Frogn
    ('38187773-3159-5020-a23c-b2abae6ffee9'::uuid, 'Norway'),  -- Egersund
    ('b9966ded-8e4a-59ec-ad5f-b4b702d3f5bc'::uuid, 'Norway'),  -- Eik-Tønsberg
    ('43203b89-1b06-5837-9af7-b339ae63f75a'::uuid, 'Norway'),  -- Fana
    ('32079314-1da5-5d78-b1b6-9336de38b5ed'::uuid, 'Norway'),  -- Fauske/Sprint
    ('cbee38c2-41fb-5782-92b5-264ccae58290'::uuid, 'Norway'),  -- FK Fyllingsdalen
    ('ab1f1632-c1d8-5246-813b-6b820e2391d8'::uuid, 'Norway'),  -- FK Haugesund
    ('626a1727-df7d-52cc-8357-20b3d91309d1'::uuid, 'Norway'),  -- FK Haugesund (W)
    ('ad665968-375f-56b5-96c7-6c543f097917'::uuid, 'Norway'),  -- Fløya
    ('d599af91-0803-584b-be7c-0588f3132e5b'::uuid, 'Norway'),  -- Førde
    ('03cc4d6e-f767-5a1b-9dac-44d9688ceaa0'::uuid, 'Norway'),  -- Fram Larvik
    ('4fe30298-779d-53e6-a6bf-34c7f8a6d752'::uuid, 'Norway'),  -- Frigg
    ('1bb31a9c-86ae-5383-9bb8-710f7c65e32d'::uuid, 'Norway'),  -- Gamle Oslo
    ('733ceb77-5470-595b-b830-04eab0a50824'::uuid, 'Norway'),  -- Gjøvik-Lyn
    ('f095e435-644a-5a0b-af99-44aea0687e8c'::uuid, 'Norway'),  -- Grorud
    ('425632ac-c333-5ae5-9bfe-a1d7e7d14805'::uuid, 'Norway'),  -- Heming
    ('fef6bf50-6534-52ff-91e6-f76f90a7225a'::uuid, 'Norway'),  -- Hødd
    ('31385841-1319-5f89-ab23-9fd8f74d657b'::uuid, 'Norway'),  -- Hønefoss (W)
    ('ffa3e9e8-a91a-5917-917e-20891e8895fd'::uuid, 'Norway'),  -- Jerv
    ('9c622271-f354-5c7f-81e7-10cf5ab4c79a'::uuid, 'Norway'),  -- Kongsvinger
    ('07f1f94c-5494-5775-a39f-77c29024f358'::uuid, 'Norway'),  -- Konnerud
    ('c54dd1ef-fe3f-56e7-bef6-9c1bcf543a02'::uuid, 'Norway'),  -- Kristiansund
    ('ebc9d6b8-a035-5c79-8073-18a8f97c5d8a'::uuid, 'Norway'),  -- Kristiansund
    ('bddeb29d-1aab-5d43-801e-485957fe7407'::uuid, 'Norway'),  -- Kvik
    ('9d1d5979-97e6-53ab-bda2-54e19cd440af'::uuid, 'Norway'),  -- Kvik Halden
    ('ab8052a6-0e45-5b7d-a7b8-7fa30650a727'::uuid, 'Norway'),  -- Levanger
    ('0ed629bf-2774-5032-bd72-8bafdd98c0e0'::uuid, 'Norway'),  -- Lillehammer FK
    ('8a1e93b6-9f2e-5979-a85c-edbd25093a29'::uuid, 'Norway'),  -- Lokomotiv Oslo FK
    ('89a55579-3175-5426-8c70-f667f61fad27'::uuid, 'Norway'),  -- LSK Kvinner (W)
    ('eb922939-6f44-5204-b587-47c3a324efc0'::uuid, 'Norway'),  -- Lyn
    ('1798c386-9b90-53e4-a5f6-205b1c43df0f'::uuid, 'Norway'),  -- Lyn Fotball (W)
    ('33d501bf-693a-5db6-b967-a2efa49984e2'::uuid, 'Norway'),  -- Lysekloster
    ('f959979f-0b5d-5bea-a755-536646721762'::uuid, 'Norway'),  -- Mandalskameratene
    ('e5582956-2584-5347-b537-10400908c106'::uuid, 'Norway'),  -- Mjøndalen
    ('c4d09e55-e938-5622-94f3-54833a4d6380'::uuid, 'Norway'),  -- Molde (W)
    ('6995137c-49c8-5976-81ea-2272532c428c'::uuid, 'Norway'),  -- Moss
    ('0cdf017d-1991-55a3-811a-e422db2b0edd'::uuid, 'Norway'),  -- Nardo
    ('7948d169-914e-5f9e-a56f-404f13052ed4'::uuid, 'Norway'),  -- Nordstrand
    ('877e03c1-3223-568c-9b39-667fc3e42328'::uuid, 'Norway'),  -- Notodden
    ('f691bae5-78c9-597a-b0cf-87c57f8415ad'::uuid, 'Norway'),  -- NTNUI
    ('5453e407-050c-5e21-9504-5b7add10db68'::uuid, 'Norway'),  -- Odds Ballklubb
    ('d6dc2477-7db7-5934-8866-71c821f93fcb'::uuid, 'Norway'),  -- Oppsal
    ('5efde02b-757b-5e66-b249-2ad0936fc03a'::uuid, 'Norway'),  -- Orkla
    ('d439e770-91f1-507f-bb6e-1b8c9f3e7807'::uuid, 'Norway'),  -- Ørn Horten
    ('9ed9cac2-add9-5d97-aecf-faaa002ac186'::uuid, 'Norway'),  -- Os
    ('8957e454-7b7d-57a9-aea1-2ea8b78e8e8d'::uuid, 'Norway'),  -- Pors
    ('60f42440-4f7e-5fa7-b8eb-a437a1a0bda9'::uuid, 'Norway'),  -- Ranheim
    ('3880f4c5-fac8-507c-bae7-5623584ecb88'::uuid, 'Norway'),  -- Raufoss
    ('1953eb19-953b-5376-9b09-eccf9dc0e03d'::uuid, 'Norway'),  -- Ready
    ('65a9d5b7-5355-56e3-b696-5b2d7208110e'::uuid, 'Norway'),  -- Røa (W)
    ('f2bf4f4d-55d2-57ef-a4e4-df6884b65178'::uuid, 'Norway'),  -- Rosenborg
    ('b59962ce-1a7f-5fe9-8f82-661b703873b9'::uuid, 'Norway'),  -- Rosenborg BK (W)
    ('575f32d6-9f0f-5070-bd9b-afcedb0d6dab'::uuid, 'Norway'),  -- Sandefjord
    ('5c0fa175-78fe-5f29-91ba-7d835c954512'::uuid, 'Norway'),  -- Sandefjord
    ('2477c831-a339-5a46-a53d-adee3d68bfc4'::uuid, 'Norway'),  -- Sandnes Ulf
    ('c2fe4c53-b89f-5f5b-8ba7-3ebb900a681b'::uuid, 'Norway'),  -- Sandviken
    ('0eea08f8-7ce2-5d10-813f-768aa0cde53e'::uuid, 'Norway'),  -- Sogndal
    ('8e408a37-eb29-5082-996c-64db11e8024a'::uuid, 'Norway'),  -- Sotra Sportsklubb
    ('df7e6c79-65fc-5394-8b41-c9ee65886b74'::uuid, 'Norway'),  -- Spjelkavik
    ('85f1e321-e65e-5c25-b8f8-a0308d39c3d3'::uuid, 'Norway'),  -- Staal Jørpeland
    ('3bf0b010-8f6f-5bb6-b112-ead3635f6f4f'::uuid, 'Norway'),  -- Stabæk
    ('763e4769-6184-53c6-b2bf-88dd642756a2'::uuid, 'Norway'),  -- Stabæk (W)
    ('de634ffb-baf4-5949-8259-fdb424ba107d'::uuid, 'Norway'),  -- Stord
    ('bb985360-7023-581e-9210-b26a9a898b2e'::uuid, 'Norway'),  -- Strømmen
    ('e862f557-fa64-5dac-80b4-3be7b3ddea77'::uuid, 'Norway'),  -- Strømsgodset
    ('4a67a76e-4579-5ae5-95fe-f36401213de3'::uuid, 'Norway'),  -- Træff
    ('c3f45f14-e727-5e02-8f58-0c281224a6ff'::uuid, 'Norway'),  -- Tromsdalen
    ('645b7181-984d-5a3d-a268-ec503068397c'::uuid, 'Norway'),  -- Union Carl Berner
    ('cff9bbf7-691e-53ab-bb49-5431e439ab33'::uuid, 'Norway'),  -- Våg
    ('7a77e955-0421-5fde-8c50-8d0020fb2558'::uuid, 'Norway'),  -- Vålerenga (W)
    ('339db7ed-066c-5b1c-a556-955db8f8f0c4'::uuid, 'Norway'),  -- Vard Haugesund
    ('4fe0eeba-ffea-53cd-ad88-af3dc2e1d5b7'::uuid, 'Norway'),  -- Varegg
    ('d8703d0d-f5af-5df6-ab1b-8ce5c900cbb3'::uuid, 'Norway'),  -- Vidar
    ('670a458c-8362-5165-8446-e07ddc9bd70d'::uuid, 'Norway'),  -- Viking (W)
    ('a7a53d3f-f9dd-508b-a1c6-bb2b83be5e00'::uuid, 'Norway'),  -- Vindbjart
    ('5d61b02c-de75-56be-937f-3319ada70914'::uuid, 'Norway'),  -- Volda
    ('12ae0c20-db33-5045-ab90-1ca90a29feaa'::uuid, 'Oman'),  -- Al Seeb (Oma)
    ('68886a28-a05e-52ad-a293-ec9f7990f4ef'::uuid, 'Panama'),  -- Alianza FC
    ('8a9f1015-6acb-51ab-bbc9-3fb30baae9ad'::uuid, 'Panama'),  -- CD Árabe Unido
    ('0b275349-801b-51ab-9950-4533394e63a5'::uuid, 'Panama'),  -- CD Plaza Amador
    ('eed30db7-cc69-5e64-a7e6-e930705a10c7'::uuid, 'Panama'),  -- CD Universitario
    ('2b85b39c-70e1-5daf-b62a-f0d3198715c1'::uuid, 'Panama'),  -- Herrera FC
    ('1916d738-72e9-55d3-8044-5fbb8f5add42'::uuid, 'Panama'),  -- Independiente de La Chorrera
    ('3d5398a2-61f4-59f5-b591-885e7877eb92'::uuid, 'Panama'),  -- San Francisco FC
    ('6ab6d764-6c26-5d2d-bc04-886992494ec8'::uuid, 'Panama'),  -- Sporting San Miguelito
    ('a880f390-17ad-51c9-a1a5-bf3a69a5362f'::uuid, 'Panama'),  -- Tauro FC
    ('a940bbff-5265-5e7a-9ac7-ac4554810a04'::uuid, 'Panama'),  -- UMECIT FC
    ('34f68ef0-26ef-58a8-8941-30109c9209da'::uuid, 'Panama'),  -- Union Cocle
    ('b31e9152-aa8a-54d8-b330-a9c30be4ceea'::uuid, 'Panama'),  -- Veraguas United
    ('f5de02e2-12e2-5288-a299-fadd38816ab0'::uuid, 'Paraguay'),  -- 12 de Octubre
    ('5710b938-a154-5e53-9e3d-cd9b3f8fc52a'::uuid, 'Paraguay'),  -- 2 de Mayo
    ('99fe6614-8be7-5185-9c1a-5c091a876fe3'::uuid, 'Paraguay'),  -- 2 de Mayo
    ('417bde37-2ae0-5c22-a374-33b6f8520d94'::uuid, 'Paraguay'),  -- 3 de Febrero
    ('a03fa865-8a89-5e72-a1c3-2d8adc5b71c4'::uuid, 'Paraguay'),  -- 3 de Noviembre
    ('385d3f35-88f9-57b4-97be-07cfdff1aaa6'::uuid, 'Paraguay'),  -- Amambay
    ('29a68c20-c17d-556b-a0f6-98ebd1feb0d5'::uuid, 'Paraguay'),  -- Atlético Colegiales
    ('b7d8cbe0-9ae1-59cf-8c20-ca2aee9c2112'::uuid, 'Paraguay'),  -- Atlético Tembetary
    ('6996bd00-fc0d-5a94-b63b-01437f23d54f'::uuid, 'Paraguay'),  -- Cerro Porteño
    ('be353605-ecd4-541e-8a2a-33ce74f01736'::uuid, 'Paraguay'),  -- Cerro Porteño
    ('a9cc0129-30bb-58a5-8b81-ae4cf8398c7d'::uuid, 'Paraguay'),  -- Club Guaraní
    ('76690006-becd-58fe-9f1a-c2a473ec7178'::uuid, 'Paraguay'),  -- Club Martin Ledesma
    ('c22de20c-3102-51c0-9e0f-c2ffa4fbd608'::uuid, 'Paraguay'),  -- Club River Plate
    ('e8e0df38-2dc1-5181-8ee6-2134603160c1'::uuid, 'Paraguay'),  -- Club Sportivo Carapegua
    ('93afe043-4868-5d56-a67c-bb51e89162ef'::uuid, 'Paraguay'),  -- Cristobal Colon FC
    ('7d3f4614-a7cb-56f6-b88d-b4729ea563e6'::uuid, 'Paraguay'),  -- Deportivo Obrero
    ('6d48d8e8-f21c-5ff8-8dc3-09b7940fb81b'::uuid, 'Paraguay'),  -- Deportivo Santani
    ('97d90010-042f-5b8b-9759-665407cab3b7'::uuid, 'Paraguay'),  -- Fernando de la Mora
    ('5bfdcb7f-4a0c-5d97-8930-509756c60167'::uuid, 'Paraguay'),  -- Fulgencio Yegros
    ('c0157487-1910-5622-a1d2-113073e0ce6e'::uuid, 'Paraguay'),  -- General Caballero
    ('118bfa26-378a-55a4-9227-b76b887b5d78'::uuid, 'Paraguay'),  -- General Caballero JLM
    ('3f1b2471-3dce-5370-b290-bd4dca6f0b7b'::uuid, 'Paraguay'),  -- Guairena
    ('1db8e88f-4e25-5424-afd9-bfadd0f331be'::uuid, 'Paraguay'),  -- Guaraní
    ('a08a573d-8d8d-5eff-a40d-5162b1ce39cd'::uuid, 'Paraguay'),  -- Independiente CG
    ('b73e4bd4-3e40-55cc-ade5-f78b14692c5d'::uuid, 'Paraguay'),  -- Libertad
    ('eba43e2e-4072-5b34-be23-3e4a65961232'::uuid, 'Paraguay'),  -- Libertad
    ('699bc813-cdfb-500f-b6f2-7907cd3069f3'::uuid, 'Paraguay'),  -- Luqueño
    ('1d8c2162-9e8f-58a1-906d-af426ce2d2fa'::uuid, 'Paraguay'),  -- Nacional
    ('c7fe48ba-95eb-56bb-9ee6-c5073a488e07'::uuid, 'Paraguay'),  -- Nacional Asunción
    ('4f6f8a25-e9f8-544e-b6ff-17689109ebf8'::uuid, 'Paraguay'),  -- Olimpia
    ('538ec79d-20e9-5e9d-a2ab-35a767e31675'::uuid, 'Paraguay'),  -- Olimpia
    ('d4997de0-20d3-55dc-b6cc-b1d0d550e802'::uuid, 'Paraguay'),  -- Oriental
    ('3bf616c4-d985-5027-9c92-76f040024b09'::uuid, 'Paraguay'),  -- Recoleta
    ('9e2f3293-8c17-52af-a448-fce25dadd15a'::uuid, 'Paraguay'),  -- Recoleta
    ('c566339b-b9fb-5d41-9853-21306a3831b8'::uuid, 'Paraguay'),  -- Resistencia
    ('07f2f005-af30-5732-8437-1ad14ca57411'::uuid, 'Paraguay'),  -- Rubio Ñú
    ('16668a02-0217-5a5e-bd67-5c69210d3778'::uuid, 'Paraguay'),  -- Rubio Ñú
    ('9fa48ca5-8e87-5a81-8e9f-f6ca6fcf1ab8'::uuid, 'Paraguay'),  -- Sol de America
    ('7bfcc4d3-4f96-5577-9ee4-c6c93ba2e0b0'::uuid, 'Paraguay'),  -- Sport Colombia
    ('f6f89ebc-9f01-5397-bd53-294d8421d857'::uuid, 'Paraguay'),  -- Sport Colonial
    ('2aa5beb0-5bac-5f97-8a76-5bbcd4fd88b3'::uuid, 'Paraguay'),  -- Sportivo Ameliano
    ('2ca0f2e5-2f19-58dc-b1f0-2d10cad31a8e'::uuid, 'Paraguay'),  -- Sportivo Ameliano
    ('0865d8cc-3020-5bc6-a18e-d0f14925e205'::uuid, 'Paraguay'),  -- Sportivo Iteno
    ('428fc79d-1011-5684-8d3e-ec49bd13e6a5'::uuid, 'Paraguay'),  -- Sportivo Luqueño
    ('17bf88f8-c887-5514-8155-4c4cebc3f2be'::uuid, 'Paraguay'),  -- Sportivo San Lorenzo
    ('7c8a0be6-3747-52be-a0ad-733cdd47779c'::uuid, 'Paraguay'),  -- Sportivo San Lorenzo
    ('214ed1d4-9ee4-5c95-b30b-a04551476c9f'::uuid, 'Paraguay'),  -- Sportivo Trinidense
    ('afabb63b-e15b-5305-9931-24dbbd974033'::uuid, 'Paraguay'),  -- Sportivo Trinidense
    ('433dae10-3e24-5d85-b01d-43a4f39ec143'::uuid, 'Paraguay'),  -- Tacuary
    ('4a78f9f7-90b7-5666-bacf-a9d46692e530'::uuid, 'Paraguay'),  -- Valois Rivarola
    ('2c4a47fe-1455-5565-b1bd-4645312eaae7'::uuid, 'Peru'),  -- ADC Juan Pablo II
    ('be25a1aa-fb66-50f4-aa92-95af928aa704'::uuid, 'Peru'),  -- ADT
    ('6cc015d6-abbe-5d94-9ba0-c49a667615ce'::uuid, 'Peru'),  -- Alianza Atlético
    ('16a36643-c3f2-5067-9559-b06a1179035c'::uuid, 'Peru'),  -- Alianza Lima
    ('537bf2ca-291c-58e4-bde8-6409bc295bdf'::uuid, 'Peru'),  -- Asociación Deportiva Tarma
    ('80f98c42-dc17-58db-b1f2-50a48730858c'::uuid, 'Peru'),  -- Atlético Grau
    ('cc8cc436-1c80-5d89-bacf-dd5e6f7ecd42'::uuid, 'Peru'),  -- Atlético Grau
    ('0c4c61c2-4a86-5be3-974d-0210ff12706a'::uuid, 'Peru'),  -- CD UT Cajamarca
    ('8e69d3d3-a00c-59a1-a60d-db29c1127892'::uuid, 'Peru'),  -- Cienciano
    ('c97a8fa5-413d-5d15-b907-3370a6e341f0'::uuid, 'Peru'),  -- Cienciano
    ('4de456c2-6972-58c0-9b04-75466c3b2c6d'::uuid, 'Peru'),  -- Club Deportivo Moquegua
    ('0157f0a9-0211-5c13-8a10-df3c06f8309c'::uuid, 'Peru'),  -- Comerciantes Unidos
    ('60c79983-fd0c-5bee-abab-b2101cd943dd'::uuid, 'Peru'),  -- Comerciantes Unidos
    ('710019e2-5ff0-5fef-b534-96fdfe47b766'::uuid, 'Peru'),  -- Cusco FC
    ('118c89a8-e8ae-52bf-b76f-b624c1aa99f4'::uuid, 'Peru'),  -- Deportivo Garcilaso
    ('23f4428f-41e9-52a4-b3fa-28f447430488'::uuid, 'Peru'),  -- Deportivo Garcilaso
    ('9704deb5-c5ee-55fe-aa2b-4d88d0736e52'::uuid, 'Peru'),  -- Deportivo Moquegua
    ('3bbff471-1c73-52ef-ab0a-11b6a6d156d0'::uuid, 'Peru'),  -- FBC Melgar
    ('33556f29-4493-5dc3-a50e-d338e3d5caa9'::uuid, 'Peru'),  -- FC Cajamarca
    ('892e8d9e-8262-5704-96a9-d924fcdf3e99'::uuid, 'Peru'),  -- FC Cajamarca
    ('dba0ab49-e52b-5822-ab49-ad6f4faaf937'::uuid, 'Peru'),  -- Juan Pablo II College
    ('043c9c4a-25e5-597e-a52a-6e43c0a123f8'::uuid, 'Peru'),  -- Los Chankas
    ('9bab7b80-cee0-5c70-b2a2-f03c9974de05'::uuid, 'Peru'),  -- Melgar
    ('62148629-afd0-5894-b51f-a67de157f812'::uuid, 'Peru'),  -- Sport Boys
    ('5853797f-1b8c-5b75-aa4f-4d3eab944d8f'::uuid, 'Peru'),  -- Sport Huancayo
    ('91628c50-4698-52ad-b9c1-f57583d00948'::uuid, 'Peru'),  -- Sport Huancayo
    ('09a601da-aaf4-530d-9fdf-5b75d70138e9'::uuid, 'Peru'),  -- Sporting Cristal
    ('7ddfcd2a-510f-5845-9245-84cfbbacd150'::uuid, 'Peru'),  -- Sporting Cristal
    ('bdfd5419-dbcb-528f-8ca5-881eaddbaf3b'::uuid, 'Peru'),  -- Universitario
    ('7d483123-ab70-5855-8cb9-3df19a4ec9b1'::uuid, 'Peru'),  -- Universitario de Deportes
    ('3a00de01-708b-589b-8043-b80821865848'::uuid, 'Peru'),  -- UTC Cajamarca
    ('6b9ca36c-adf6-5ca4-8c64-89fea2c76ab9'::uuid, 'Poland'),  -- Arka Gdynia
    ('c4163bf6-861e-5d50-8a99-cd414fbcf07d'::uuid, 'Poland'),  -- Avia Świdnik
    ('24da851c-51fe-5ada-bdb4-be5258f9fa62'::uuid, 'Poland'),  -- Chojniczanka Chojnice
    ('c7e632d6-f16d-51ff-a57f-6b1135ece1ad'::uuid, 'Poland'),  -- Chrobry Głogów
    ('75ee422d-420a-55b1-a346-e6df40a157e0'::uuid, 'Poland'),  -- Cracovia
    ('cd7e61fd-ab94-53f2-b96d-e635a66b4e88'::uuid, 'Poland'),  -- Cracovia
    ('b2ef33a8-b1ef-507b-92d5-690dd80fc92c'::uuid, 'Poland'),  -- GKS Jastrzębie
    ('9a6e182d-12cd-548a-abca-e6a5c78a03b2'::uuid, 'Poland'),  -- GKS Tychy
    ('cf27cafa-1dd4-53e7-809f-20a1cfe50d27'::uuid, 'Poland'),  -- Górnik Łęczna
    ('1d2f2b8d-d265-569c-a2f9-8431b7215eeb'::uuid, 'Poland'),  -- Górnik Zabrze
    ('7f51fe32-72e3-50e8-807b-c14dbbd7abbf'::uuid, 'Poland'),  -- Górnik Zabrze
    ('5d0ba893-d497-5f8d-8a28-bb6c31bf5b7c'::uuid, 'Poland'),  -- Hutnik Kraków
    ('7873bd7d-f27d-5067-bf94-4bb8c55139ab'::uuid, 'Poland'),  -- Jagiellonia Białystok
    ('3c191d00-06a1-5ef2-a215-f7890fca5f1f'::uuid, 'Poland'),  -- KKS 1925 Kalisz
    ('097951c9-0494-50d8-83fb-b583e8924617'::uuid, 'Poland'),  -- Kotwica Kołobrzeg
    ('1185f550-bfca-5160-86b8-e99768582341'::uuid, 'Poland'),  -- Lechia Gdańsk
    ('d4efaaa7-8bc8-549a-b6e9-5e3ed8c4ae45'::uuid, 'Poland'),  -- Lechia Zielona Góra
    ('35b7cca4-646f-551b-bec2-358824b956f4'::uuid, 'Poland'),  -- Lech Poznań
    ('a5878d03-665e-5ba8-b4d6-d491fc37bc10'::uuid, 'Poland'),  -- Lech Poznań
    ('e91ee4ae-9045-5376-a4dd-a7dca99f394f'::uuid, 'Poland'),  -- Legia
    ('2274245f-43eb-5b57-9fb9-f71b4e7841ed'::uuid, 'Poland'),  -- Legia Warszawa II
    ('09f6914d-aa19-57f8-923e-0d96019720ca'::uuid, 'Poland'),  -- ŁKS Łódź II
    ('370470d1-c7e4-53b0-b821-746125b77491'::uuid, 'Poland'),  -- Motor Lublin
    ('b472321c-9616-5891-9f16-53ee7acc1059'::uuid, 'Poland'),  -- Olimpia Elbląg
    ('a76f22a3-984f-5855-ba94-7ddc8365c88e'::uuid, 'Poland'),  -- Olimpia Grudziądz
    ('b8616e6c-724b-544c-909e-9a47b7acb7f2'::uuid, 'Poland'),  -- Podhale Nowy Targ
    ('cd5ea8e4-1ade-500e-bb7e-e5ea367b44f2'::uuid, 'Poland'),  -- Pogoń Grodzisk Mazowiecki
    ('d6a78790-df1a-53fc-af6d-a2836cce634f'::uuid, 'Poland'),  -- Pogoń Siedlce
    ('c7062df7-d6e0-54fe-aa1c-fa7ada6ec93d'::uuid, 'Poland'),  -- Polonia Warszawa
    ('5cbaa536-adca-5dc5-a1d5-f63b6f9dad12'::uuid, 'Poland'),  -- Radomiak Radom
    ('998872b4-f22a-5875-ad00-67c07c9a19ce'::uuid, 'Poland'),  -- Rekord Bielsko-Biała
    ('939d2bbf-474c-5421-84d1-95810fbccd07'::uuid, 'Poland'),  -- Resovia
    ('64aa4611-22e3-599c-bbf8-3bd3ff5aa0b3'::uuid, 'Poland'),  -- Sandecja Nowy Sącz
    ('fcb09b2b-ecb0-53a6-b53d-33cbb35bdd34'::uuid, 'Poland'),  -- SKRA Częstochowa
    ('4d5e479b-bcdf-5617-9697-95339aa84a3f'::uuid, 'Poland'),  -- Śląsk Wrocław
    ('dd602cae-dfe4-5fa3-8742-072868d9b9cf'::uuid, 'Poland'),  -- Śląsk Wrocław
    ('7be85b50-fa15-5719-9f05-51db8ffc07cf'::uuid, 'Poland'),  -- Sokół Kleczew
    ('77155008-adfe-5476-b12a-2c9520cd42be'::uuid, 'Poland'),  -- Stal Rzeszów
    ('c0ba3f75-ec2e-5b13-88b9-65f4a76d39f9'::uuid, 'Poland'),  -- Stal Stalowa Wola
    ('9c1c1eb4-6429-5d4f-b66c-56ae057bb49c'::uuid, 'Poland'),  -- Swit Skolwin
    ('0c693614-1869-567a-9c37-4c7f08bf27ae'::uuid, 'Poland'),  -- Termalica Nieciecza
    ('1d37356f-1938-548b-8223-741d3652bc99'::uuid, 'Poland'),  -- TS Podbeskidzie Bielsko-Biała
    ('49eba246-3cdb-58d4-8a5e-e596d9ce8554'::uuid, 'Poland'),  -- Wieczysta Kraków
    ('52ec57a6-9af5-5822-9946-aceccd272cc3'::uuid, 'Poland'),  -- Wisła Kraków
    ('387ef35f-6eaf-569e-8545-40d2f434cf3c'::uuid, 'Poland'),  -- Wisła Płock
    ('856ce565-76af-5bde-90db-02ec84d04d9f'::uuid, 'Poland'),  -- Wisła Płock
    ('e861accb-787f-5378-9f40-94194d51b4b8'::uuid, 'Poland'),  -- Wisła Puławy
    ('dd7d2d64-92ac-5e36-a9a6-d0e441340bf5'::uuid, 'Poland'),  -- Zagłębie II Lubin
    ('adfbe796-9c19-5842-8687-920265950b39'::uuid, 'Poland'),  -- Zagłębie Lubin
    ('f37b488c-c991-5acd-aa96-e2043107c8f9'::uuid, 'Poland'),  -- Zagłębie Lubin
    ('0b41b1cc-d986-5316-a724-c02cb4303bca'::uuid, 'Poland'),  -- Zagłębie Sosnowiec
    ('96d4987c-79ee-53ee-88dd-4a39ecb4116e'::uuid, 'Poland'),  -- Zawisza Bydgoszcz
    ('6f4ce223-3b3a-5acb-9fa0-5d56854c68c2'::uuid, 'Poland'),  -- Znicz Pruszków
    ('4119723f-28cc-54fc-ab27-97670ce20d14'::uuid, 'Portugal'),  -- Académica
    ('3f5c6162-5e64-5837-8340-07deafb48d38'::uuid, 'Portugal'),  -- Académico Viseu
    ('65701d20-f2b5-53dd-af5a-94f327cb2f97'::uuid, 'Portugal'),  -- AD Fafe
    ('0564ea62-7311-59b0-aca2-35ea555fdd2e'::uuid, 'Portugal'),  -- AD Limianos
    ('211b3b1c-48aa-58d7-8b28-6630c51fe9ec'::uuid, 'Portugal'),  -- AD Marco 09
    ('eb744df1-802f-56c2-ba98-8dcefd8ebf5d'::uuid, 'Portugal'),  -- Amarante FC
    ('7491077e-a1f6-5e50-877b-cc0399c97ce0'::uuid, 'Portugal'),  -- Atlético
    ('d122ca6f-d376-54b0-b5af-e1710c271b5e'::uuid, 'Portugal'),  -- Beira Mar
    ('63631426-f379-581a-b74c-4d2fd467a3e6'::uuid, 'Portugal'),  -- Benfica B
    ('405a41e2-601c-5992-b794-ce04829c6d78'::uuid, 'Portugal'),  -- Boavista
    ('d4e28320-1be4-5261-8401-632776258c11'::uuid, 'Portugal'),  -- Braga
    ('841488c6-65cb-52f4-8203-f26a39b86df3'::uuid, 'Portugal'),  -- Brito
    ('3d73d4c0-3638-51c9-93a2-8085e0a2705b'::uuid, 'Portugal'),  -- Caldas
    ('98c28ba0-05c0-5839-b5b4-44ed2ec681d9'::uuid, 'Portugal'),  -- Camacha
    ('03fcbddb-a95f-56b4-8db8-2b89df1eb662'::uuid, 'Portugal'),  -- Casa Pia AC
    ('5f976179-241e-5c93-9501-892f0ed41b32'::uuid, 'Portugal'),  -- Castro Daire
    ('9892d8c4-019a-51de-813b-7d18837eece7'::uuid, 'Portugal'),  -- Celoricense
    ('2c0ca155-487a-5ab6-af1a-bee633be7ce8'::uuid, 'Portugal'),  -- CF Os Belenenses
    ('e5c3bba6-78d3-5bcf-9fe7-74e2226b367e'::uuid, 'Portugal'),  -- Chaves
    ('e6ceb644-65bf-549c-8ba3-38ec84370dd3'::uuid, 'Portugal'),  -- Cinfaes
    ('891d5596-6e77-5da2-a778-68e9e45f9f73'::uuid, 'Portugal'),  -- Estoril
    ('924d2ad5-af73-50a6-9bf8-86d24a3e5984'::uuid, 'Portugal'),  -- Estrela Calheta
    ('9195faab-7a17-52dd-b45c-4a857b63e12d'::uuid, 'Portugal'),  -- Farense
    ('76e29c79-87a5-51a3-8a5f-2b8be2388e67'::uuid, 'Portugal'),  -- Fatima
    ('6e5297c0-49e0-559e-9430-6227c11c33da'::uuid, 'Portugal'),  -- Fazendense
    ('846f2723-6422-59dd-9d72-792ee07c131f'::uuid, 'Portugal'),  -- FC Alpendorada
    ('01000acc-04c2-5dc2-85ae-9e5f18afe872'::uuid, 'Portugal'),  -- FC Porto
    ('82dca260-7788-54fe-9871-d30dc47ef916'::uuid, 'Portugal'),  -- FC Porto B
    ('3cb75d13-dcda-55df-8a66-abc1f0bfd427'::uuid, 'Portugal'),  -- Feirense
    ('5671c3b6-dde0-50e5-bad5-18f8d5e7a259'::uuid, 'Portugal'),  -- Felgueiras 1932
    ('aff00254-319e-5e28-af22-a7acc7835e52'::uuid, 'Portugal'),  -- Florgrade
    ('ef2a9088-7684-5026-bd1f-6e639a7c17c2'::uuid, 'Portugal'),  -- GD Braganca
    ('5f8d6baa-6618-5c43-9c3b-d12bfba144e7'::uuid, 'Portugal'),  -- Gil Vicente
    ('f5b38eb7-b30e-507f-98ef-ec55dd8c2633'::uuid, 'Portugal'),  -- Gil Vicente
    ('39234289-1399-5bf4-96f6-78e067cc92e7'::uuid, 'Portugal'),  -- Guarda FC
    ('b74e6f86-7f67-5179-8227-e179e73fb79d'::uuid, 'Portugal'),  -- Leça
    ('c3c1faa4-67a9-57e2-820a-bbd2e69c1469'::uuid, 'Portugal'),  -- Leixões
    ('1b034da8-9e39-58be-a63d-60f6533a121e'::uuid, 'Portugal'),  -- Louletano
    ('97078abf-69fb-52a7-8de4-92236229eced'::uuid, 'Portugal'),  -- Lusitânia Lourosa
    ('43bb2be6-a0f9-51f8-91a8-7518ebdaa703'::uuid, 'Portugal'),  -- Lusitano de Évora
    ('45dfab4d-dd53-501e-ab97-6e61d3e9835e'::uuid, 'Portugal'),  -- Machico
    ('487e5d9b-1cea-5fa2-a372-855a7a20f36a'::uuid, 'Portugal'),  -- Mafra
    ('d41ae16d-1d3a-5a31-8bbc-d1404b6030d4'::uuid, 'Portugal'),  -- Maia Lidador
    ('9d6f1ac5-fcc8-53c4-854a-b2089eece1d9'::uuid, 'Portugal'),  -- Marítimo
    ('12686164-b7b2-5fe7-b0e4-f83909eb6f24'::uuid, 'Portugal'),  -- Moreirense
    ('38c2e169-89fc-500d-9474-fa08ecb456d3'::uuid, 'Portugal'),  -- Mortagua
    ('48e13b1f-c031-59ff-96c9-f5b9d1e6a253'::uuid, 'Portugal'),  -- Naval 1893
    ('1bfe9756-a567-5939-b55d-d3221d60cbba'::uuid, 'Portugal'),  -- Nazarenos
    ('8a137bda-3f24-5c48-b2b8-cac1bee866e8'::uuid, 'Portugal'),  -- Oliveirense
    ('b07057b1-310f-5a92-94f1-5e8b1da33f2e'::uuid, 'Portugal'),  -- Os Marialvas
    ('38b314cb-afa5-5ac4-b295-c1003b65a76c'::uuid, 'Portugal'),  -- Ovarense
    ('bef4b12e-e901-59ad-9b95-ae5d368b7415'::uuid, 'Portugal'),  -- Paços de Ferreira
    ('4fec3e89-50da-5c46-b18b-409a21098dcc'::uuid, 'Portugal'),  -- Paredes
    ('b8a140bc-b10b-5277-8485-ed828b67566c'::uuid, 'Portugal'),  -- Penafiel
    ('5e5c543c-232d-5538-ac9a-7d915d4706e9'::uuid, 'Portugal'),  -- Ponte da Barca
    ('10eb9458-96fe-5870-86f7-4e297fd2eeb9'::uuid, 'Portugal'),  -- Portimonense
    ('e3f28ee9-6c8e-528f-a5ac-54a7dffb61a8'::uuid, 'Portugal'),  -- Rebordosa
    ('9e9a6755-e22d-5cdb-b38c-fcdb0d0cb90c'::uuid, 'Portugal'),  -- Salgueiros
    ('4db5bdbf-a413-559b-b8c0-b9dbab23c5a8'::uuid, 'Portugal'),  -- Santarém
    ('9454dad9-4225-5580-bfac-e305a9aad738'::uuid, 'Portugal'),  -- SB Castelo Branco
    ('bc733905-8eb6-5c48-af67-6c2cdca31766'::uuid, 'Portugal'),  -- SC João Ver
    ('91de2613-276c-5d83-b545-24345df33b85'::uuid, 'Portugal'),  -- Sertanense
    ('d64547d6-14b1-5928-8a0b-12900c539243'::uuid, 'Portugal'),  -- Sousense
    ('5b279495-701e-5c4e-b390-131e9687356e'::uuid, 'Portugal'),  -- Sporting Covilhã
    ('bf5d89b1-be2e-54c5-96a2-f4c9a3118a69'::uuid, 'Portugal'),  -- Sporting CP
    ('4e2f9cad-b75b-571b-ae8f-a71af6c2ae3b'::uuid, 'Portugal'),  -- Sporting CP B
    ('4e6b4a0e-69ec-53b6-836a-f5f0ff47ec98'::uuid, 'Portugal'),  -- Tondela
    ('f225c94d-c0af-5b98-9a73-864c5303088b'::uuid, 'Portugal'),  -- Torreense
    ('aa30dcff-8783-598e-9a3d-fc6284d3f778'::uuid, 'Portugal'),  -- Trofense
    ('a2eb9604-01de-5870-92e2-1e8c2f31e381'::uuid, 'Portugal'),  -- Uniao Da Serra
    ('effe2373-949b-570e-b607-ce0f8c7d2902'::uuid, 'Portugal'),  -- União de Leiria
    ('f901555f-e050-5acc-b4b3-70d51d55ef2f'::uuid, 'Portugal'),  -- Uniao Lamas
    ('b5ea8578-3949-5641-bd44-79709d6bf86b'::uuid, 'Portugal'),  -- Varzim
    ('9bcc5784-1f23-54ef-8436-4c294e42da6b'::uuid, 'Portugal'),  -- Vianense
    ('88434e7e-f09b-5d21-8a75-f5ee888a99ac'::uuid, 'Portugal'),  -- Vila Mea
    ('2905dafb-c04d-51ba-8390-301f0bfe8f81'::uuid, 'Portugal'),  -- Vilaverdense FC
    ('ecaf7eb0-4031-5045-975a-49ddc974df23'::uuid, 'Portugal'),  -- Vinhais
    ('69d22bab-f0c3-5ed9-81c7-7d3e1342f2a1'::uuid, 'Portugal'),  -- Vitória de Guimarães B
    ('ac150615-7a73-587c-ae7d-1fc463e3b962'::uuid, 'Portugal'),  -- Vitória de Sernache
    ('42c77ea6-a07b-5bb4-9684-957fb4a83d76'::uuid, 'Portugal'),  -- Vizela
    ('d60508a3-e654-559c-9d71-aa80e0efdde3'::uuid, 'Qatar'),  -- Al Ahli
    ('df074bea-579e-5a55-a03e-52702e7981b4'::uuid, 'Qatar'),  -- Al-Ahli
    ('3e393768-a85a-5d51-aee7-4c44c5e7e88f'::uuid, 'Qatar'),  -- Al Arabi
    ('7ea52dbf-b8c2-5ddb-9d3f-eff6248d410f'::uuid, 'Qatar'),  -- Al-Arabi
    ('671d8bf0-8263-585a-8039-1cc84fd811ca'::uuid, 'Qatar'),  -- Al-Bidda SC
    ('e7e94006-61a3-567d-b2ff-66222534b902'::uuid, 'Qatar'),  -- Al Duhail
    ('70936ea6-33d7-59ab-8c06-7505c7e82d28'::uuid, 'Qatar'),  -- Al-Duhail SC
    ('3a8d8555-3379-5fef-ae3c-7deaf8828711'::uuid, 'Qatar'),  -- Al Gharafa
    ('da726ea2-3c3e-55b6-8927-7dae376f830b'::uuid, 'Qatar'),  -- Al-Gharafa
    ('2884f728-0aa3-5379-aef7-8409512c5214'::uuid, 'Qatar'),  -- Al-Gharafa II
    ('48d95c4a-59a6-59f7-a960-4f9e3c8d772e'::uuid, 'Qatar'),  -- Al-Kharaitiyat SC
    ('abbf27ec-572b-5354-b9c0-8c524b59712b'::uuid, 'Qatar'),  -- Al-Khor
    ('32696342-33d5-591c-b548-1acd7bfbadb2'::uuid, 'Qatar'),  -- Al Markhiya
    ('8f037b73-af0b-5719-9c55-7139f26b10f3'::uuid, 'Qatar'),  -- Al Mesaimeer
    ('d9b59ff8-49a3-5f72-b852-137f4a218e36'::uuid, 'Qatar'),  -- Al Rayyan
    ('98d08d2b-4516-5de5-a9a2-3af8bfe6ba70'::uuid, 'Qatar'),  -- Al-Rayyan
    ('5b5bd82d-fbf8-52af-882f-fe98ecbb8981'::uuid, 'Qatar'),  -- Al-Rayyan II
    ('31645cc4-367c-5234-9585-d58719928791'::uuid, 'Qatar'),  -- Al Sadd
    ('095b5faa-a57e-56a3-9782-df50e269a285'::uuid, 'Qatar'),  -- Al-Sadd
    ('bb950a45-7d09-5cae-a541-b10dcf46118f'::uuid, 'Qatar'),  -- Al Sailiya
    ('7161db67-d647-5481-8fc2-0e8caa5ea3d5'::uuid, 'Qatar'),  -- Al-Sailiya
    ('9864e9c9-2c4b-52ef-a472-d915f5f50fb5'::uuid, 'Qatar'),  -- Al Shahaniya
    ('011c1a57-995e-50b1-8701-8e17147c3859'::uuid, 'Qatar'),  -- Al-Shahaniya
    ('b00be8b5-441b-55d8-8051-89bc652fa487'::uuid, 'Qatar'),  -- Al Shamal
    ('b0910da0-80f0-5acd-8660-f172556a5e98'::uuid, 'Qatar'),  -- Al-Shamal
    ('645e9280-fbfa-5e57-9a1d-ea0ec46070d7'::uuid, 'Qatar'),  -- Al-Shamal II
    ('74015936-021f-5094-9b29-d62fc9379a35'::uuid, 'Qatar'),  -- Al Wakrah
    ('eafd370c-290a-5274-848d-d815ab047714'::uuid, 'Qatar'),  -- Lusail City
    ('9ea8b261-b8bd-5c8c-89a5-05946aa645cf'::uuid, 'Qatar'),  -- Lusail SC
    ('0fe1e85c-5b73-501e-8bd1-a546b0ac68ed'::uuid, 'Qatar'),  -- Qatar SC
    ('29cf2d5f-f5a6-5cbf-9233-b26ede5ee760'::uuid, 'Qatar'),  -- Qatar SC
    ('e5506bdc-f058-5c98-9c2c-a26252dfc274'::uuid, 'Romania'),  -- Argeș
    ('64f15f96-c3be-56ef-bd5d-e313cebf8e48'::uuid, 'Romania'),  -- ASU Politehnica Timișoara
    ('06bc74da-09c9-5c5f-b72c-ef7d459818cc'::uuid, 'Romania'),  -- Botoșani
    ('5dc40558-a1b2-592d-9746-d178563cc3af'::uuid, 'Romania'),  -- Botoșani
    ('d786127a-3bf7-577b-9fa1-767bad3be1fc'::uuid, 'Romania'),  -- Cetatea Suceava
    ('5fd3fd6c-1d61-5468-aa70-11727d680ed6'::uuid, 'Romania'),  -- CFR Cluj
    ('cdce9099-464b-5607-83bb-46d708b00717'::uuid, 'Romania'),  -- CFR Cluj
    ('48e8e6a8-811b-5bb8-9eb7-60df9b297d30'::uuid, 'Romania'),  -- Chindia Târgoviște
    ('5953de89-a830-511a-865e-0a8a5c13d48e'::uuid, 'Romania'),  -- Comunal Șelimbăr
    ('8b46ba13-824e-5d97-8904-e72082f49706'::uuid, 'Romania'),  -- Concordia Chiajna
    ('bfe53a73-e3f1-5231-be92-274708bbd894'::uuid, 'Romania'),  -- Corvinul Hunedoara
    ('061b93ca-4995-5fe4-a980-17e325dfcb0d'::uuid, 'Romania'),  -- CS Afumați
    ('e853b71a-cb1a-53ca-b8f5-30f8c7504dbc'::uuid, 'Romania'),  -- CSC Dumbrăvița
    ('a1f50962-aad4-5858-8e24-34df23b80633'::uuid, 'Romania'),  -- CS Dinamo București
    ('449a26a5-b547-575c-a651-b384001a8dc2'::uuid, 'Romania'),  -- Csikszereda Miercurea Ciuc
    ('d6605a0a-763c-5d24-8d48-3f62628c5eea'::uuid, 'Romania'),  -- CSL Ștefănești
    ('b746c309-f1ac-5839-a311-8c86822d9594'::uuid, 'Romania'),  -- CSM Olimpia Satu Mare
    ('010c750c-3120-535a-ac3a-d569ee918a04'::uuid, 'Romania'),  -- CSM Reșița
    ('559db3ea-882f-58c4-a9d6-876755b54810'::uuid, 'Romania'),  -- CSM Slatina
    ('800be95c-6603-5e25-b548-f00a744a4b66'::uuid, 'Romania'),  -- Dinamo Bucureşti
    ('216d958b-b77b-59ad-85e8-26784bea3112'::uuid, 'Romania'),  -- Dinamo București
    ('c2009656-2051-5990-b440-e50ed94bb5a9'::uuid, 'Romania'),  -- Farul Constanţa
    ('ae6b94ea-049d-5fae-afc5-e70ba6aae287'::uuid, 'Romania'),  -- FC Argeș Pitesti
    ('87af5000-40da-5b0a-891e-00eea92c8958'::uuid, 'Romania'),  -- FC Metaloglobus București
    ('1ebe81cf-ad3d-5b51-844a-4e63bc4d1115'::uuid, 'Romania'),  -- FCSB
    ('96fd0fdc-db89-53e6-9dc0-da7a65622f69'::uuid, 'Romania'),  -- FCSB
    ('6d4457b8-76b9-5c06-8706-a391d53bc7a8'::uuid, 'Romania'),  -- FC Unirea Slobozia
    ('7cda8650-6521-5f55-9504-2700271d1128'::uuid, 'Romania'),  -- FCV Farul Constanța
    ('9a5e5e5b-4d22-55f5-bc31-070423a8915f'::uuid, 'Romania'),  -- FC Voluntari
    ('2e02f9ef-d6cd-5569-bd8c-0f829b6d9e42'::uuid, 'Romania'),  -- Gloria Bistrița
    ('78efa340-b5c2-5f30-bd52-42528e7973b4'::uuid, 'Romania'),  -- Oţelul Galați
    ('1c38cbcb-753e-5c94-a3de-1b588baf5690'::uuid, 'Romania'),  -- Oțelul Galați
    ('01b2c15c-7a6e-5c59-a92c-1fab15777f6a'::uuid, 'Romania'),  -- Petrolul 52
    ('7397e4eb-a036-501d-9d2c-561a62c40f47'::uuid, 'Romania'),  -- Petrolul Ploiești
    ('07699b51-cf4a-5c7b-9e8a-38dace081d3a'::uuid, 'Romania'),  -- Popești Leordeni
    ('d7341b76-a1bf-5315-b73e-2dfb4701a098'::uuid, 'Romania'),  -- Râmnicu Vâlcea
    ('ff6c491b-e905-5adb-bfd7-c7938c54eed4'::uuid, 'Romania'),  -- Rapid Bucureşti
    ('6a00aa8c-5648-5c86-85cf-ba76361f3224'::uuid, 'Romania'),  -- Rapid București
    ('ff42e3c6-49e7-5941-a96a-87ba9ff9fa0e'::uuid, 'Romania'),  -- Sepsi
    ('c2f1fbc8-1329-536a-8a04-ce2121e070e7'::uuid, 'Romania'),  -- Sepsi OSK
    ('aa5c76b5-f8c5-5476-ab0e-2d818846d263'::uuid, 'Romania'),  -- Steaua București
    ('7a55be82-2f1d-5e3c-90c3-a8eef1350132'::uuid, 'Romania'),  -- Universitatea Cluj
    ('a6f8d0af-1d0b-54a6-8099-b5c959cf4dba'::uuid, 'Romania'),  -- Universitatea Cluj
    ('fe77aad0-80a2-5795-81a3-7cc0aa99c3bf'::uuid, 'Romania'),  -- Universitatea Craiova
    ('40dca951-e38f-57a1-b7b8-3db7de411978'::uuid, 'Romania'),  -- UTA Arad
    ('dc36b59c-ddf9-54fb-9b15-9e72a64d1e06'::uuid, 'Romania'),  -- UTA Arad
    ('63092d7a-45f2-5108-b24b-7a1e06f448e7'::uuid, 'Russia'),  -- Akron Togliatti
    ('8934e0c0-e27a-52e1-9ac3-9fa7eb47a046'::uuid, 'Russia'),  -- Akron Togliatti
    ('379d3853-cce8-532e-a279-fea14bccb114'::uuid, 'Russia'),  -- Baltika
    ('fbda17f0-0b32-5950-9728-dcc3d651ae73'::uuid, 'Russia'),  -- CSKA Moscow
    ('7ab07a57-85a8-5179-b8b8-7c08f6606a8f'::uuid, 'Russia'),  -- Dynamo Makhachkala
    ('8359b957-7f66-5fc4-b4a9-c4a7a20d0720'::uuid, 'Russia'),  -- Dynamo Makhachkala
    ('7f16d8e1-466a-58d4-bd12-adc28e4d1a48'::uuid, 'Russia'),  -- Fakel
    ('7fba4109-1b25-5eb9-9fe1-0a23552329fb'::uuid, 'Russia'),  -- Fakel
    ('23a3d158-77bd-5868-8115-71779b1f254e'::uuid, 'Russia'),  -- FC Chelyabinsk
    ('37f1caae-0350-5e7a-a495-ecb4c6e84ff7'::uuid, 'Russia'),  -- FC Krasnodar
    ('68f828be-ada9-5870-a4ea-3b64d0e09faf'::uuid, 'Russia'),  -- FC Krasnodar
    ('41c64d06-5b1b-53dc-b641-3c4c3dcd194c'::uuid, 'Russia'),  -- FC Orenburg
    ('764e7518-7478-5004-afc4-87ab5efdc8e7'::uuid, 'Russia'),  -- FC Orenburg
    ('4d9416ac-7e60-5600-94b9-0e0a8d7167c4'::uuid, 'Russia'),  -- FC Rostov
    ('c98f9348-8846-5085-9c78-57488435e601'::uuid, 'Russia'),  -- FC Rostov
    ('cff67bdb-7331-50d9-8122-d77d2a170292'::uuid, 'Russia'),  -- FC Ufa
    ('185fae13-e538-50ce-ad65-e8b04cd92e34'::uuid, 'Russia'),  -- FC Yenisey Krasnoyarsk
    ('58e7ce6c-35e5-5ad3-b250-37c232d65dec'::uuid, 'Russia'),  -- FK Akhmat
    ('35f0ac89-ea0f-596e-90c8-c0a64dc04caa'::uuid, 'Russia'),  -- Krylya Sovetov Samara
    ('b655a785-bfad-58d1-b27e-ea5a0812692b'::uuid, 'Russia'),  -- Krylya Sovetov Samara
    ('a80b3f8e-ae4f-52c2-801b-b1ae82d318ec'::uuid, 'Russia'),  -- Leningradets
    ('88c9d2bc-1938-5d60-ae9f-aa8c90f847e2'::uuid, 'Russia'),  -- Lokomotiv Moscow
    ('bfad07f2-37a8-51f8-bbfc-1a44cc111285'::uuid, 'Russia'),  -- Lokomotiv Moscow
    ('493660f2-1504-557a-9029-20aa4b0e1c39'::uuid, 'Russia'),  -- Neftekhimik
    ('5fc009cc-e5fc-5439-b124-9d2b16f7bbe5'::uuid, 'Russia'),  -- Nizhny Novgorod
    ('baafb5c6-c227-5c50-abfb-08184af10313'::uuid, 'Russia'),  -- PFC Sochi
    ('6b0de43b-5c6e-5e53-823b-7872cf6291ea'::uuid, 'Russia'),  -- Rodina
    ('28b33cde-c46b-5ec6-9de0-c488655f62b4'::uuid, 'Russia'),  -- Spartak Moscow
    ('d1e8b469-60e9-5347-96de-4eaf1a290a53'::uuid, 'Russia'),  -- Spartak Moscow
    ('cb4e9e4e-8b33-5635-a6eb-6d2b4fd6d186'::uuid, 'Russia'),  -- Torpedo Moscow
    ('0ffc4913-39b2-5d7d-bc8d-7a8f1d144f29'::uuid, 'Russia'),  -- Ural
    ('5e3ecfe9-b295-56d7-9e32-435ce6a78cc9'::uuid, 'Russia'),  -- Veles Moscow
    ('22c2a83d-6a45-5937-ba6a-0c9bbe39d89c'::uuid, 'Russia'),  -- Zenit St. Petersburg
    ('aa4e5173-c0b8-562e-bb2e-368bcee1a962'::uuid, 'Russia'),  -- Zenit St. Petersburg
    ('7a5a0941-03e5-531e-a1d6-ed08e8677f8a'::uuid, 'Saudi Arabia'),  -- Abha
    ('71ae954a-48a2-5894-a572-b1423c3a9dd5'::uuid, 'Saudi Arabia'),  -- Al Ahli
    ('d284685e-09b2-5525-a3b9-e99241e683f3'::uuid, 'Saudi Arabia'),  -- Al Ahli
    ('b6009f34-a655-557a-96f5-88899adc1417'::uuid, 'Saudi Arabia'),  -- Al Ahli SC W
    ('1c5e52f8-3362-5a07-af09-2cbbd2918af5'::uuid, 'Saudi Arabia'),  -- Al Akhdoud
    ('9f7141c7-defa-5d76-96cf-b6beb4f225f7'::uuid, 'Saudi Arabia'),  -- Al Akhdoud
    ('28ce5828-2e2c-5b88-b414-029f7ad7a077'::uuid, 'Saudi Arabia'),  -- Al Bukayriyah
    ('47ada172-dfea-5145-8d00-78208cacceaf'::uuid, 'Saudi Arabia'),  -- Al Bukayriyah
    ('3976f178-cd9e-5fad-bd1c-0987e5acff30'::uuid, 'Saudi Arabia'),  -- Al Diriyah
    ('b6a9f1ba-3807-5759-a4b8-76a0e78a2a81'::uuid, 'Saudi Arabia'),  -- Al Diriyah
    ('1388f807-d569-5d0f-8b94-37a1f36723fc'::uuid, 'Saudi Arabia'),  -- Al-Ettifaq
    ('b185ac61-2ad2-5b5d-8108-c8553a48397f'::uuid, 'Saudi Arabia'),  -- Al-Ettifaq
    ('0fd3bfaa-2672-59ae-9864-401d1683ab13'::uuid, 'Saudi Arabia'),  -- Al-Faisaly
    ('6b351c8a-0a97-5d97-9ed2-fa825f1054e9'::uuid, 'Saudi Arabia'),  -- Al Fateh FC
    ('e774a2cb-2873-5575-a124-7b6dc04c8f8f'::uuid, 'Saudi Arabia'),  -- Al Fateh FC
    ('f17601b5-ee72-59f1-9295-86e08d0f63b8'::uuid, 'Saudi Arabia'),  -- Al-Fayha
    ('1820e5f0-3ad5-58ce-8e6b-97215e28bfad'::uuid, 'Saudi Arabia'),  -- Al Hazem
    ('cbb10679-9da9-5e46-bcf1-098cd25d202d'::uuid, 'Saudi Arabia'),  -- Al Hazem
    ('00b2d28f-d2e6-5fc0-9df0-3ab5a8918206'::uuid, 'Saudi Arabia'),  -- Al Hilal
    ('8612ed65-a2a1-5712-a038-de0b65d06427'::uuid, 'Saudi Arabia'),  -- Al Hilal
    ('e02ea740-3893-5b5c-94f8-ab9cfd4790b7'::uuid, 'Saudi Arabia'),  -- Al Hilal W
    ('768735ab-ffd9-516c-8f9d-dd04929907ea'::uuid, 'Saudi Arabia'),  -- Al Ittihad
    ('a4d6f1c0-ea42-5321-a874-7934f3475bd4'::uuid, 'Saudi Arabia'),  -- Al Ittihad
    ('e6b5c86b-41a2-5dff-881f-b4d88ef7acab'::uuid, 'Saudi Arabia'),  -- Al Ittihad W
    ('a1a93099-0a37-540d-9f41-0636f780b1e4'::uuid, 'Saudi Arabia'),  -- Al Jabalain
    ('d600d8ed-898e-5072-b99d-3ad6c4683d33'::uuid, 'Saudi Arabia'),  -- Al Jabalain
    ('82dd115e-041d-5240-879c-36b2aea8d5ae'::uuid, 'Saudi Arabia'),  -- Al-Jandal
    ('af91a50e-6d2b-5800-9876-cd1db7a93073'::uuid, 'Saudi Arabia'),  -- Al-Jandal
    ('2be13f75-6fa3-56c6-bc21-7c2b1cce0dd1'::uuid, 'Saudi Arabia'),  -- Al Jeel
    ('42f8f325-d346-5239-939b-5aa406e85c74'::uuid, 'Saudi Arabia'),  -- Al Jeel
    ('aee4e486-b610-55bf-9bec-626053719d57'::uuid, 'Saudi Arabia'),  -- Al Khaleej
    ('e031ce8c-d84f-537f-828b-505892c0bed1'::uuid, 'Saudi Arabia'),  -- Al Khaleej
    ('2b69377d-109d-5fbf-b7ff-6d8a2511dd9c'::uuid, 'Saudi Arabia'),  -- Al Kholood
    ('3568c699-5314-5df2-8d2b-afb0f36e7799'::uuid, 'Saudi Arabia'),  -- Al Kholood
    ('e2fe10ff-b39a-5657-a5db-787afa2c983b'::uuid, 'Saudi Arabia'),  -- Al Najma
    ('15fedda9-8dff-51a7-a54b-824bf8868620'::uuid, 'Saudi Arabia'),  -- Al Nassr FC
    ('f4990989-1af9-501b-8705-83942747c451'::uuid, 'Saudi Arabia'),  -- Al Nassr FC
    ('64d1b79d-afa4-5000-86b5-f759db4d0a1c'::uuid, 'Saudi Arabia'),  -- Al Nassr W
    ('51b9d870-b689-5bba-afc0-87d5ac3597ec'::uuid, 'Saudi Arabia'),  -- Al-Orobah FC
    ('777e0a43-aff7-5cb9-9f7d-c781454dad7b'::uuid, 'Saudi Arabia'),  -- Al-Orobah FC
    ('16738782-8bad-584b-af5c-6a70bdaaeb2f'::uuid, 'Saudi Arabia'),  -- Al Qadisiya W
    ('51edfd65-2a79-55cb-89d3-b163ea2f07aa'::uuid, 'Saudi Arabia'),  -- Al Qadsiah
    ('7c26d712-a163-5e4f-a6f7-40c55bdf0771'::uuid, 'Saudi Arabia'),  -- Al Qadsiah
    ('519820ea-bcb0-5cc8-8610-81c9bfe437c7'::uuid, 'Saudi Arabia'),  -- Al-Raed
    ('92c1953b-7dfd-57aa-9046-a8be4b7d3631'::uuid, 'Saudi Arabia'),  -- Al-Raed
    ('fc6680de-ee89-5c56-b3fd-c1821a275a06'::uuid, 'Saudi Arabia'),  -- Al Riyadh
    ('2d262241-83fe-5bf7-8e66-4f4cf42bde57'::uuid, 'Saudi Arabia'),  -- Al-Saqer FC
    ('d5b5e321-012b-5e07-a144-653fb723d633'::uuid, 'Saudi Arabia'),  -- Al-Saqer FC
    ('9b1537f9-eeaa-582b-9ee6-df10ccf2703b'::uuid, 'Saudi Arabia'),  -- Al Shabab
    ('8bb66d08-1b82-5d27-8452-1a7f812424f3'::uuid, 'Saudi Arabia'),  -- Al Taee
    ('e990c560-1496-554a-a397-c552691e6021'::uuid, 'Saudi Arabia'),  -- Al Taraji W
    ('89a50385-b039-5de5-a366-2627633dfa2e'::uuid, 'Saudi Arabia'),  -- Al-Ula FC
    ('c40ee94e-7dcd-5b66-a011-1e957344f798'::uuid, 'Saudi Arabia'),  -- Al-Ula FC
    ('a30aee11-338a-53fb-972f-a8d2e46dba8a'::uuid, 'Saudi Arabia'),  -- Al Ula W
    ('2c40f32d-f824-55dd-aa09-1dc679ad0589'::uuid, 'Saudi Arabia'),  -- Al-Wehda
    ('3633d094-d6e7-5457-98d4-884e44e572ea'::uuid, 'Saudi Arabia'),  -- Al-Zulfi
    ('7bd6dbd2-8c04-514c-af22-90cbafc2abe3'::uuid, 'Saudi Arabia'),  -- Al-Zulfi
    ('a23d2aed-37fb-5a1b-8b02-2a52df83e1e4'::uuid, 'Saudi Arabia'),  -- Damac FC
    ('86c4302d-c2f3-56dc-b1e8-7f0653980354'::uuid, 'Saudi Arabia'),  -- Hajer
    ('a4048934-d935-51de-b32d-c41f606a4950'::uuid, 'Saudi Arabia'),  -- Hajer
    ('dd2f76cf-94dc-521f-b3ac-1b588660deda'::uuid, 'Saudi Arabia'),  -- Jeddah
    ('e0625fa2-823b-5c97-a674-b4760e771579'::uuid, 'Saudi Arabia'),  -- Jeddah
    ('9ea8f7ee-1f95-5fbc-b0e9-8f733be9f85d'::uuid, 'Saudi Arabia'),  -- Neom SC
    ('9f77902b-d545-50fd-84a9-bb0302a5b9af'::uuid, 'Saudi Arabia'),  -- Neom SC
    ('1200cf53-12af-59d1-8079-e252e77bb144'::uuid, 'Saudi Arabia'),  -- Neom SC W
    ('013709d0-4088-58ad-9089-853caf831761'::uuid, 'Scotland'),  -- Airdrieonians
    ('4e5360c1-c0d2-5290-8b75-a1a48c8943b0'::uuid, 'Scotland'),  -- Albion Rovers
    ('7613f671-71ae-55d6-b619-b5128a071e59'::uuid, 'Scotland'),  -- Alloa Athletic
    ('babd01a7-f67e-5f7d-ad48-702546d784e3'::uuid, 'Scotland'),  -- Arbroath
    ('11185962-c034-5450-b783-95e8bf92774b'::uuid, 'Scotland'),  -- Ayr United
    ('0c930c33-e5a3-5f24-914e-ac4ae0005e91'::uuid, 'Scotland'),  -- Banks O'Dee
    ('8aed3428-de5a-5eac-84e5-bd7548c1f4af'::uuid, 'England'),  -- Berwick Rangers
    ('4dd75a05-3d90-50e8-aa3c-1aa64765b540'::uuid, 'Scotland'),  -- Bo'ness United
    ('7c1266b0-8868-5500-8955-30c09bdd3a3e'::uuid, 'Scotland'),  -- Bonnyrigg Rose
    ('d500cfc8-c5e0-5f94-9d87-16ea6ad868d6'::uuid, 'Scotland'),  -- Brechin City
    ('15b33e74-e941-5d59-ac3b-f6bfdf1068df'::uuid, 'Scotland'),  -- Brora Rangers
    ('b16c40b5-0a58-5b58-ab0d-6493f44d984c'::uuid, 'Scotland'),  -- Broxburn Athletic
    ('865570c1-6b20-5fcb-b706-1ef04d70d827'::uuid, 'Scotland'),  -- Buckie Thistle
    ('2d18608d-2fa0-5591-b2e7-a7c57c22c130'::uuid, 'Scotland'),  -- Caledonian Braves
    ('515d1919-dc62-5ca7-b892-4dcca0876da6'::uuid, 'Scotland'),  -- Celtic B
    ('d23549fa-3be7-57f3-a73f-18f4f3ea2724'::uuid, 'Scotland'),  -- Clachnacuddin
    ('98eae0f5-293f-58ba-aa95-20326bc1811a'::uuid, 'Scotland'),  -- Clydebank
    ('0f8706e1-d3de-507a-b840-035bb6e978e8'::uuid, 'Scotland'),  -- Cove Rangers
    ('0c9fbdc4-b972-5c2d-bce5-29aaad63904f'::uuid, 'Scotland'),  -- Cowdenbeath
    ('48a194b0-0df0-52c5-b255-76bb87c3f53a'::uuid, 'Scotland'),  -- Cumbernauld Colts
    ('4223d4b0-26e9-5171-af87-f3fee3b7f98a'::uuid, 'Scotland'),  -- Cumnock Juniors
    ('cb042774-3dde-529a-bfeb-e3604afeab25'::uuid, 'Scotland'),  -- Dalbeattie Star
    ('5beef5c2-6f64-599c-aee8-a27360fd5bd3'::uuid, 'Scotland'),  -- Deveronvale
    ('c6f42a05-4a00-5c15-b85d-ff49c94d8576'::uuid, 'Scotland'),  -- Dundee FC
    ('1e6f6d37-9ef5-5b00-befb-f8a2d662b100'::uuid, 'Scotland'),  -- Dundee United
    ('c1e18c4b-2c90-52fc-b820-ace718fdb66b'::uuid, 'Scotland'),  -- Dunfermline Athletic
    ('d96e64e1-919f-5b7b-8bcb-3c4774d70146'::uuid, 'Scotland'),  -- East Fife
    ('4b424659-5c1b-5a80-a05a-0723130acbeb'::uuid, 'Scotland'),  -- East Kilbride
    ('66d8d2ce-36ab-5fc6-9bbf-94b34a1f50e1'::uuid, 'Scotland'),  -- East Stirlingshire
    ('03fbe717-8e8e-5b03-9f8c-86336a4aa6ac'::uuid, 'Scotland'),  -- Falkirk
    ('06b53035-7ac5-55d1-a8d9-865107471e17'::uuid, 'Scotland'),  -- Falkirk
    ('9c07f29b-6381-5994-88e9-a494de0a0115'::uuid, 'Scotland'),  -- Formartine United
    ('421f0e79-8345-501c-97b1-59a5e9a135fc'::uuid, 'Scotland'),  -- Forres Mechanics
    ('d9c9b2ea-4f7d-5f12-b5b4-c1c5e8fa9bdc'::uuid, 'Scotland'),  -- Fraserburgh
    ('1fd9f439-dcfa-575e-af53-0da43a0af13a'::uuid, 'Scotland'),  -- Gala Fairydean Rovers
    ('b8a965a3-2419-54fe-b434-9eebc9cdc2f6'::uuid, 'Scotland'),  -- Greenock Morton
    ('72d3b674-4f42-53dc-b9c0-679a26dd067e'::uuid, 'Scotland'),  -- Gretna FC 2008
    ('b92fcce6-ff4e-5550-9488-6a160a4e4338'::uuid, 'Scotland'),  -- Hamilton Academical
    ('4e0e5e1a-af64-556c-8ed3-87735d146e72'::uuid, 'Scotland'),  -- Heart of Midlothian
    ('970a5cc8-665c-50f2-8437-ac0c912e4924'::uuid, 'Scotland'),  -- Hibernian
    ('92dbac55-e583-5575-aaf2-7f640950fa9c'::uuid, 'Scotland'),  -- Hill Of Beath
    ('f66d0b87-fe65-5e55-942f-59a634637fa2'::uuid, 'Scotland'),  -- Huntly
    ('965d212c-64c8-5f0b-a351-394f640d57a6'::uuid, 'Scotland'),  -- Invergordon
    ('c1bf7bc1-e4b4-5c67-b99c-9cf8264d3779'::uuid, 'Scotland'),  -- Inverness Caledonian Thistle
    ('3216e47e-588d-5c4c-a6a6-0cdaea94054e'::uuid, 'Scotland'),  -- Inverurie Loco Works
    ('18e95a7a-504d-50b2-9b55-fb562f5fa4db'::uuid, 'Scotland'),  -- Keith
    ('b7e8f1ac-f7c2-5d49-9bca-67732d6a1125'::uuid, 'Scotland'),  -- Kilmarnock
    ('4789ce6e-1a2e-54dd-95fa-a9b4f7d0c932'::uuid, 'Scotland'),  -- Kilwinning Rangers
    ('ef6d15e6-161e-5fb4-b284-8ff2af1377ef'::uuid, 'Scotland'),  -- Largs Thistle
    ('94b2c602-912c-5077-a631-c5ef295f42e5'::uuid, 'Scotland'),  -- Livingston
    ('58479c19-c060-5599-be4f-5ccd1f2167e4'::uuid, 'Scotland'),  -- Lochee United
    ('31a67dc3-4124-5daf-8764-e3b3a23d11ce'::uuid, 'Scotland'),  -- Lossiemouth
    ('7faf5e3e-6201-5f9c-97ac-7a62c330fb6f'::uuid, 'Scotland'),  -- Montrose
    ('3bd05048-b29e-5de2-8cad-cfa868411c0c'::uuid, 'Scotland'),  -- Musselburgh
    ('3e95d4fe-a649-57e6-9dcc-ee43a4f99208'::uuid, 'Scotland'),  -- Nairn County
    ('1d464319-ff01-50d9-bc15-6e3f32dce3a7'::uuid, 'Scotland'),  -- Newton Stewart
    ('8e046372-fc54-507b-8eba-404c2be88fed'::uuid, 'Scotland'),  -- Partick Thistle
    ('b7b5378c-8465-5227-98b2-b1398fd1d8de'::uuid, 'Scotland'),  -- Peterhead
    ('03a5c0e8-fc97-571a-af9e-52e58077b0e4'::uuid, 'Scotland'),  -- Pollok
    ('a92639f3-cde4-51ec-9647-886aa1290581'::uuid, 'Scotland'),  -- Queen of the South
    ('c182d66f-3c5f-5eca-abc2-884b6a5f39f9'::uuid, 'Scotland'),  -- Queen's Park
    ('feebf7c8-1f59-5476-aa36-06990d9746aa'::uuid, 'Scotland'),  -- Raith Rovers
    ('0cde7789-7594-54e6-bddd-6e43c2951e8f'::uuid, 'Scotland'),  -- Rangers
    ('2eb8b41c-ee5f-5164-8e1b-ff364d9eb863'::uuid, 'Scotland'),  -- Renfrew FC
    ('eb937d81-143a-50da-8133-1608b8efeedf'::uuid, 'Scotland'),  -- Ross County
    ('83b17618-d0de-5d30-801a-67e692fac211'::uuid, 'Scotland'),  -- Rothes
    ('5eb58928-d189-59f3-a5ad-cb4b1f8c7f33'::uuid, 'Scotland'),  -- Stenhousemuir
    ('53d3c7bc-9969-5475-8de5-a1f24aa66858'::uuid, 'Scotland'),  -- Stirling University FC
    ('c4873e51-e0bc-5922-95fa-28a6fe43d1d0'::uuid, 'Scotland'),  -- St Johnstone
    ('3a3b4676-b39a-5b95-aa76-ca32fbae6130'::uuid, 'Scotland'),  -- St. Mirren
    ('ea264cb9-e775-5a90-8390-67b5d76bdf83'::uuid, 'Scotland'),  -- Strathspey Thistle
    ('fbb0b516-3cbb-5aaa-b41d-2ebd3856b9db'::uuid, 'Scotland'),  -- Tranent
    ('aefe28db-4d12-5e26-918e-d1730a78b216'::uuid, 'Scotland'),  -- Troon Juniors
    ('b38c457a-6d22-5a55-8bb6-e3630245ff6d'::uuid, 'Scotland'),  -- Turriff United
    ('d4ca4824-6cf1-5dc1-bf79-d95ceb7d2727'::uuid, 'Scotland'),  -- Wick Academy
    ('17349e59-91aa-5236-ad13-2ba1974d8c21'::uuid, 'Serbia'),  -- Čukarički
    ('1b0f6b8a-26ad-5bb0-b7c1-8386cb704a8c'::uuid, 'Serbia'),  -- Čukarički
    ('29c3e930-bcfd-5bb0-896b-7204bc24c07f'::uuid, 'Serbia'),  -- FK Crvena Zvezda
    ('95a78088-ebc1-5ba3-ac24-5bf5d22e70c2'::uuid, 'Serbia'),  -- FK Crvena Zvezda
    ('45d88669-a3c4-559f-b7d8-064301bacf4d'::uuid, 'Serbia'),  -- FK IMT Beograd
    ('5bb6aff4-cec8-55cc-8d8f-e4dcff700196'::uuid, 'Serbia'),  -- FK Radnički 1923
    ('342b4ac6-a82f-59d7-96e3-62d3aae24f94'::uuid, 'Serbia'),  -- FK Radnik Surdulica
    ('a6b1fcbd-659d-562d-9e71-6c755ff8f4fc'::uuid, 'Serbia'),  -- FK Zemun
    ('8d27a5a2-05b3-5a7c-904f-5170b81221c4'::uuid, 'Serbia'),  -- IMT
    ('133c8fa3-4c95-5cc0-8afb-f55fd4c2e4aa'::uuid, 'Serbia'),  -- Mačva Šabac
    ('ba957ffd-0a51-540f-a18d-1ca1dbba466d'::uuid, 'Serbia'),  -- Mačva Šabac
    ('743e96a1-bd1e-5102-af14-9581521e8ee8'::uuid, 'Serbia'),  -- Mladost Lučani
    ('ef4cd748-cffe-5cd4-9969-2900601ed651'::uuid, 'Serbia'),  -- Novi Pazar
    ('03241a3d-d5f5-5107-ab94-161c1f323ae8'::uuid, 'Serbia'),  -- OFK Beograd
    ('78756794-d480-55f2-8663-b706409a6b01'::uuid, 'Serbia'),  -- Partizan Beograd
    ('31339982-4428-54f9-b5e3-631dbf925f7a'::uuid, 'Serbia'),  -- Radnički 1923
    ('161ae639-2965-514d-b90d-7ab0f59b3976'::uuid, 'Serbia'),  -- Radnik Surdulica
    ('0d3ce85b-68fe-55db-87f1-f27b1193c3bd'::uuid, 'Serbia'),  -- Železničar Pančevo
    ('f986e054-1648-5560-a8fd-9f3afe0a8ee5'::uuid, 'Singapore'),  -- Balestier Khalsa FC
    ('c9888f2e-4efb-59ae-8078-2317cea6eef6'::uuid, 'Singapore'),  -- FC Jurong
    ('c4ff08b3-fa19-5142-975e-9ead4d13aa89'::uuid, 'Singapore'),  -- FC Jurong II
    ('722485a6-a56d-5292-b8b3-bf2db5f74d9f'::uuid, 'Singapore'),  -- Geylang II
    ('d730a272-f36a-5a94-a406-e51067e6d5ed'::uuid, 'Singapore'),  -- Geylang International FC
    ('7d49e817-a2fc-58c3-83fa-4eb4ffd44e58'::uuid, 'Singapore'),  -- Hougang United FC
    ('5dfe3650-8a83-57a3-af93-9593e5354fee'::uuid, 'Singapore'),  -- Lion City II
    ('601a5683-b385-584c-8a5f-1b18c17f4794'::uuid, 'Singapore'),  -- Lion City Sailors FC
    ('38fb33d2-0469-569d-b343-c297bd000ae0'::uuid, 'Singapore'),  -- Tampines Rovers FC
    ('a0f8f7e9-735f-504c-a57e-2a0d71329d35'::uuid, 'Singapore'),  -- Tanjong Pagar United FC
    ('e80d95f2-b4c4-5371-906e-31ec55530096'::uuid, 'Singapore'),  -- Young Lions
    ('1bcfdb6b-4619-5a3a-b3e2-094a7987e42c'::uuid, 'Singapore'),  -- Young Lions II
    ('6bad2fd5-39b8-5d4e-a27a-fbcbaac0b8c6'::uuid, 'Slovakia'),  -- Baník Lehota pod Vtacnikom
    ('058a6d8f-05d8-5a12-8e5f-5121326324ad'::uuid, 'Slovakia'),  -- Banik Prievidza
    ('3f5e9cfb-c2ed-596a-9c46-0952bc9f0d8b'::uuid, 'Slovakia'),  -- Beluša
    ('dabe3530-b548-524e-85ff-6596362b15cb'::uuid, 'Slovakia'),  -- Besenov
    ('4d327932-17c9-57a2-b6bb-77e0969b857e'::uuid, 'Slovakia'),  -- DAC 1904
    ('24fa0ed4-8c3a-5cd8-9461-05d5196f692c'::uuid, 'Slovakia'),  -- DAC 1904 Dunajska Streda
    ('b58366ab-5647-53ea-9524-f825fc85b085'::uuid, 'Slovakia'),  -- Dolný Kubín
    ('5c41d11d-3ef7-5d51-ad4d-ec97bfe993db'::uuid, 'Slovakia'),  -- Dukla Banská Bystrica
    ('622f006e-72d3-51b2-bb67-38f9f66afe46'::uuid, 'Slovakia'),  -- Dukla Banská Bystrica
    ('110acca4-ddac-5dd8-b490-762a0250d367'::uuid, 'Slovakia'),  -- FC Košice
    ('27ef2fe9-d85c-5671-8ee9-dc40520483e6'::uuid, 'Slovakia'),  -- FC Lokomotíva Košice
    ('07dd37aa-1641-588b-8983-718410942ae8'::uuid, 'Slovakia'),  -- FC Rohoznik
    ('d33348bb-fe7c-5458-a04f-c928d60b8994'::uuid, 'Slovakia'),  -- FC STK 1914 Šamorín
    ('82aae295-d6c9-5dfa-9abf-661f4ca66341'::uuid, 'Slovakia'),  -- FKM Nové Zámky
    ('107d8b0c-5752-502a-b216-9cd6c8063d1c'::uuid, 'Slovakia'),  -- FK Pohronie
    ('149d43a9-6dd3-57f5-a467-7fd9a036a9a0'::uuid, 'Slovakia'),  -- FK Rača Bratislava
    ('11179a92-41bf-5ded-ac8c-bc9472745d13'::uuid, 'Slovakia'),  -- FK Spišská Nová Ves
    ('e7d17709-4d19-58f8-a674-c3a79744dab0'::uuid, 'Slovakia'),  -- Hamsik Academy Banská Bystrica
    ('58dbd26f-ec7a-5342-9b8b-425ea22527e8'::uuid, 'Slovakia'),  -- Humenné
    ('71478acf-cec9-5844-ad5d-aa57379e3da5'::uuid, 'Slovakia'),  -- Komárno
    ('b0a1a9c9-d1e5-5820-8cb3-6b38acb3d513'::uuid, 'Slovakia'),  -- Komárno
    ('7efd2059-eb3f-558a-9b39-d4fbd24587d1'::uuid, 'Slovakia'),  -- Košice
    ('aa4803bd-c336-5eeb-9908-12f57facc04a'::uuid, 'Slovakia'),  -- Lipany
    ('17dc4229-2d47-50c8-962e-37e92153dd55'::uuid, 'Slovakia'),  -- Liptovský Mikuláš
    ('a6b3e6a8-75a4-5dc7-b661-77c91bd8fce1'::uuid, 'Slovakia'),  -- Lokomotíva Devinska Nová Ves
    ('421fd232-5ab0-58c2-a644-d2e1601d830f'::uuid, 'Slovakia'),  -- Malženice
    ('efa87fec-f8cf-5349-b1cd-41e1c30e26bc'::uuid, 'Slovakia'),  -- MFK Snina
    ('12843205-f67b-55c3-8560-f66fed009a3c'::uuid, 'Slovakia'),  -- MFK Vranov nad Topľou
    ('d8cc82a7-1f8d-5843-a056-c3ede52f2a5b'::uuid, 'Slovakia'),  -- MŠK Fomat Martin
    ('d32e857f-258b-54a8-98f0-fe810ca16653'::uuid, 'Slovakia'),  -- MSK Novohrad Lucenec
    ('948ef127-e266-5a87-b205-c3b7e52050e3'::uuid, 'Slovakia'),  -- OK Častkovce
    ('01244aa9-8aae-54b0-9752-5b0bb4ed6674'::uuid, 'Slovakia'),  -- Partizán Bardejov
    ('9ed381cb-14e0-53fb-a815-3944327fc7fb'::uuid, 'Slovakia'),  -- Podbrezová
    ('feb0762f-ed52-547b-b7d4-82e32e1a18df'::uuid, 'Slovakia'),  -- Podkonice
    ('ab8a298b-87e3-57f2-b03d-94bb55d09330'::uuid, 'Slovakia'),  -- Považská Bystrica
    ('6c9bdd43-5126-535e-8f37-e99ddc20d8df'::uuid, 'Slovakia'),  -- Ružomberok
    ('fa16797e-8490-5e71-b305-53793fd9b3d2'::uuid, 'Slovakia'),  -- Ružomberok
    ('fdb1e410-99d4-543c-8d69-6d7ad3ba7162'::uuid, 'Slovakia'),  -- Sitno Banská Stiavnica
    ('1f397659-6309-5e7d-a8de-d224513d6ff8'::uuid, 'Slovakia'),  -- Skalica
    ('3834b529-7922-5796-a835-005d1d8ab3b7'::uuid, 'Slovakia'),  -- Skalica
    ('04eb00ad-c172-5823-a9f0-04deb81bdaa6'::uuid, 'Slovakia'),  -- SKF Sereď
    ('1c0796aa-2d98-538a-9d4f-94f1382586e3'::uuid, 'Slovakia'),  -- Slavoj Boleraz
    ('5501df84-ddd7-5c7f-854e-32ff8d59f76a'::uuid, 'Slovakia'),  -- Slavoj Trebišov
    ('4c50c6d3-e8d5-5842-bc36-d80d6d881325'::uuid, 'Slovakia'),  -- Slovan Bratislava
    ('5c251033-efb0-5827-96d2-454a7afb2e05'::uuid, 'Slovakia'),  -- Slovan Bratislava
    ('586cdbd0-6a75-5851-a6e8-81621977ace8'::uuid, 'Slovakia'),  -- Slovan Galanta
    ('e4c4f0a6-35a6-5f12-a557-1c01e49a6af9'::uuid, 'Slovakia'),  -- Spartak Myjava
    ('b32587d7-6d16-56e3-be68-8897d5da3874'::uuid, 'Slovakia'),  -- Spartak Trnava
    ('ee920a07-6aa5-5966-b8b7-d2a35be99019'::uuid, 'Slovakia'),  -- Spartak Trnava
    ('e5adb14a-a9d5-5432-b83e-1969ec0c6b15'::uuid, 'Slovakia'),  -- Spissky Stiavnik
    ('1eaf4fb3-cea9-5cb8-b657-3194bd53d186'::uuid, 'Slovakia'),  -- Tatran Prešov
    ('3c91f78a-2d2b-5666-b1e6-1e1dfc90a57e'::uuid, 'Slovakia'),  -- TJ Baník Kalinovo
    ('767910ed-4c3c-523e-aa56-cc69e806384c'::uuid, 'Slovakia'),  -- TJ Druzstevnik Siladice
    ('c75b614b-cca2-50d7-8050-7d37755f0f0c'::uuid, 'Slovakia'),  -- TJ Horne Saliby
    ('bc50aeed-813b-5f23-be3c-dfd46e26ef92'::uuid, 'Slovakia'),  -- TJ Tatran Oravské Veselé
    ('d0efbc97-94c9-584c-ab60-032bf4f79563'::uuid, 'Slovakia'),  -- Tovarniky
    ('72104f8f-277c-564a-804c-c449ffbba5ae'::uuid, 'Slovakia'),  -- Trenčín
    ('88b9863e-652c-55dc-98e7-a6459839aabe'::uuid, 'Slovakia'),  -- Trenčín
    ('f5e9ace9-e895-53d8-8702-495234ebd129'::uuid, 'Slovakia'),  -- Visnove
    ('4bac9da5-6740-51ec-990e-f280d90de241'::uuid, 'Slovakia'),  -- Zeleziarne Podbrezová
    ('2e81f0f5-b54c-53d5-af99-390d3baaba5e'::uuid, 'Slovakia'),  -- Zemplín Michalovce
    ('c51f1cfb-1d1c-51d6-b952-176158d7484d'::uuid, 'Slovakia'),  -- Zemplín Michalovce
    ('540448f7-7c61-5011-aa89-a41555ce37af'::uuid, 'Slovakia'),  -- Žilina
    ('e4c9053f-c122-5d5e-a8fb-6930087c2da6'::uuid, 'Slovakia'),  -- Žilina
    ('7df5cd1e-04aa-5913-ac83-667e7bd9a439'::uuid, 'Slovakia'),  -- Zlaté Moravce
    ('7ebfb051-d2d9-5509-ac7c-97f24cb2e0d9'::uuid, 'Slovenia'),  -- Aluminij
    ('4af51656-bed8-5a59-9ab7-8f5aca9c7c46'::uuid, 'Slovenia'),  -- Domžale
    ('9f03c579-dbd7-5dcd-ba62-be8592aa1d41'::uuid, 'Slovenia'),  -- Koper
    ('02610fce-d3f4-5849-b097-d8fa8173b79d'::uuid, 'Slovenia'),  -- Maribor
    ('0387d800-e670-592d-b2a1-82a988b23480'::uuid, 'Slovenia'),  -- Mura
    ('7590e476-6779-5667-a049-c272478d63a3'::uuid, 'Slovenia'),  -- Nafta
    ('5cde82a8-17c3-526c-9e2c-938e442faf2d'::uuid, 'Slovenia'),  -- NK Bravo
    ('de0629a9-bf2a-5119-a899-4ddbe03631b8'::uuid, 'Slovenia'),  -- Nk Brinje Grosuplje
    ('930a2832-e748-524d-8de8-7dfcaff26ec4'::uuid, 'Slovenia'),  -- NK Celje
    ('bea99c34-fd20-5b52-ad2e-adc7496a26c7'::uuid, 'Slovenia'),  -- Olimpija Ljubljana
    ('89bbc228-d285-549a-a381-4f6a0b07af4b'::uuid, 'Slovenia'),  -- Primorje
    ('9110488a-2bb7-51bb-9a50-bc7ecac7915e'::uuid, 'Slovenia'),  -- Radomlje
    ('6804e5ba-bd26-5b4d-96fd-eb07b0efa28a'::uuid, 'South Africa'),  -- AmaZulu FC
    ('ffbdb3cf-cd8d-57cf-9c4a-3739a7e1ff16'::uuid, 'South Africa'),  -- AmaZulu FC
    ('08d7a689-334c-5536-a41c-e404779e1f55'::uuid, 'South Africa'),  -- Chippa United
    ('eb60fee8-15b7-58a7-9310-3ba76a40c050'::uuid, 'South Africa'),  -- Chippa United
    ('6fe9f088-760c-5c98-b0cd-3030de26d192'::uuid, 'South Africa'),  -- Durban City
    ('eb36d356-c420-59a0-96ff-8472205e1313'::uuid, 'South Africa'),  -- Durban City
    ('481f7222-8149-56b6-ab71-94f78307ed6a'::uuid, 'South Africa'),  -- Kaizer Chiefs
    ('5ea896ba-f448-5fa5-89d7-b341d3e29aa1'::uuid, 'South Africa'),  -- Kaizer Chiefs
    ('69b6e484-0198-5d53-a8ab-74c73592d74d'::uuid, 'South Africa'),  -- Kruger United
    ('714018a1-f0a8-5e2f-8134-5e752dafa7bb'::uuid, 'South Africa'),  -- Kruger United
    ('317bf330-ad51-5098-9972-069fee1c8afd'::uuid, 'South Africa'),  -- Lamontville Golden Arrows
    ('d9db0928-bf57-5c97-8ca5-1f8e3f807a14'::uuid, 'South Africa'),  -- Lamontville Golden Arrows
    ('5f7c691c-6a4b-50e9-a739-4d6dc90c3500'::uuid, 'South Africa'),  -- Mamelodi Sundowns FC
    ('8b9f033e-f1e8-5122-aa1f-340a6c8156f1'::uuid, 'South Africa'),  -- Mamelodi Sundowns FC
    ('1db9126e-456b-5a0b-8717-c49972b2ac7c'::uuid, 'South Africa'),  -- Mamelodi Sundowns W
    ('757c50d9-486f-52f4-a614-de4195b8da09'::uuid, 'South Africa'),  -- Marumo Gallants
    ('a90eaada-dd02-59b1-a96b-2a11ed7e5027'::uuid, 'South Africa'),  -- Marumo Gallants
    ('bb806a4c-0a3f-5109-a93c-86808ab09f05'::uuid, 'South Africa'),  -- Milford FC
    ('d3b48f22-8141-5bf1-b3c8-eb03e71a71d4'::uuid, 'South Africa'),  -- Milford FC
    ('09f8af51-1778-55ab-b056-cb4f98b5731d'::uuid, 'South Africa'),  -- Orlando Pirates
    ('94ae5a2e-4dc3-5bc8-96ef-7195a412e3e5'::uuid, 'South Africa'),  -- Orlando Pirates
    ('800633d6-2026-5e1d-8dd4-547764ad7124'::uuid, 'South Africa'),  -- Polokwane City
    ('cec6389f-27dc-52c2-96a6-38cb40161885'::uuid, 'South Africa'),  -- Polokwane City
    ('1072f699-d6b1-5ba1-aa8d-3be24b7d5fac'::uuid, 'South Africa'),  -- Richards Bay
    ('1d046633-12b7-5945-b6e3-d228b7438878'::uuid, 'South Africa'),  -- Richards Bay
    ('6fd80d95-b10c-5186-9f7c-04c5d2952b6a'::uuid, 'South Africa'),  -- Sekhukhune United
    ('d451fe1b-e95c-5f48-a9b2-ae3729fdb827'::uuid, 'South Africa'),  -- Sekhukhune United
    ('5bd72268-4b41-5a95-bd2f-ee63ca20af29'::uuid, 'South Africa'),  -- Siwelele
    ('8b88ee57-7572-56eb-9180-0a42281491c7'::uuid, 'South Africa'),  -- Siwelele
    ('2fa363e4-bf19-54ac-9a65-803ad7148811'::uuid, 'South Africa'),  -- Stellenbosch FC
    ('74313bd3-3a00-5044-b588-20cb610161c4'::uuid, 'South Africa'),  -- Stellenbosch FC
    ('457b6615-fb50-5d3b-b046-1d60bf6c8489'::uuid, 'South Africa'),  -- TS Galaxy
    ('c7e36567-6dfc-5585-b5f6-07f23fa28882'::uuid, 'South Africa'),  -- TS Galaxy
    ('28be26b8-877d-53e1-9562-5cf2368915eb'::uuid, 'South Korea'),  -- Ansan Greeners
    ('726b8272-be2a-536d-ba83-e9976537c1df'::uuid, 'South Korea'),  -- Busan I'Park
    ('ee04e930-7387-5b20-b2ac-2cdc24758fcc'::uuid, 'South Korea'),  -- Busan IPark
    ('5c2eee42-3343-584b-986f-07021b7a23b5'::uuid, 'South Korea'),  -- Busan Transport Corp
    ('bfc416e2-4660-523b-9978-c43451e228b1'::uuid, 'South Korea'),  -- Cheonan City
    ('d1804dbe-8399-563e-a27c-6a6ac65bd034'::uuid, 'South Korea'),  -- Chuncheon FC
    ('fa300ec5-b399-5e54-81e4-3bcf4f33d4dd'::uuid, 'South Korea'),  -- Chungnam Asan
    ('36d07ec4-4f6f-5d8f-ab5b-fd7296ca152b'::uuid, 'South Korea'),  -- Chungnam Asan FC
    ('2507219e-4030-538a-9905-f745c1f6ed8f'::uuid, 'South Korea'),  -- Daegu
    ('34c4f5a2-045f-5430-8154-ef7b8112e0c3'::uuid, 'South Korea'),  -- Daegu FC
    ('d71f66ee-77da-51d1-8b7b-e669f1f6e2b1'::uuid, 'South Korea'),  -- Daejeon Hana Citizen
    ('fc31c5b6-e32b-5602-b40e-c9c3d78f6318'::uuid, 'South Korea'),  -- Daejeon Hana Citizen
    ('1e6e59e9-66ae-5f96-8d40-89b3ea91e52c'::uuid, 'South Korea'),  -- FC Anyang
    ('cd8efe0e-f1d2-5eb8-a4c4-48de25be1f60'::uuid, 'South Korea'),  -- FC Seoul
    ('e91f946d-9804-51df-840e-8fec97834c24'::uuid, 'South Korea'),  -- FC Seoul
    ('185ff0da-827d-5b23-873d-8a8c4d60c7e1'::uuid, 'South Korea'),  -- Gimcheon Sangmu
    ('6013e5d1-2fed-5e70-a87f-29969ec8a74b'::uuid, 'South Korea'),  -- Gimhae City
    ('1e9417f5-41a0-5eb6-b2df-9e7ae8a10925'::uuid, 'South Korea'),  -- Gimhae FC 2008
    ('be50dba5-b190-51ea-a56f-8dce63233549'::uuid, 'South Korea'),  -- Gimpo FC
    ('4ff4cb1c-81ef-5371-8759-fdfbcffdef82'::uuid, 'South Korea'),  -- Gyeongnam
    ('486c1d14-443d-5661-8fd8-146a88413208'::uuid, 'South Korea'),  -- Hwaseong
    ('5143fdab-81f7-5db5-9c80-a9c99097014e'::uuid, 'South Korea'),  -- Hwaseong FC
    ('6a8935df-0fa3-59bb-87a2-5b20f0f8ccd0'::uuid, 'South Korea'),  -- Jeju SK
    ('82e56529-efea-546a-aad7-3adb88941ee8'::uuid, 'South Korea'),  -- Jeju SK
    ('4940e4ce-4cf7-5dd8-ab09-86417056e8c9'::uuid, 'South Korea'),  -- Jeonbuk Hyundai Motors FC
    ('c62f9bdd-2bc1-58a9-b2ed-94cdaaa0188c'::uuid, 'South Korea'),  -- Jeonbuk Hyundai Motors FC
    ('35b5b0b2-5775-50c9-92d1-b5e39793d569'::uuid, 'South Korea'),  -- Jeonbuk Hyundai Motors FC Reserves
    ('585ec761-fcbd-5367-8b4a-7ce54c061a88'::uuid, 'South Korea'),  -- Jeonnam Dragons
    ('d637e4d5-b984-5443-b50a-7bddeb6905e4'::uuid, 'South Korea'),  -- Jeonnam Dragons
    ('4d10d23f-415b-520a-9db1-d9a0c93233ad'::uuid, 'South Korea'),  -- Paju Frontier
    ('82354de9-ad1c-5d59-8d27-78f8119639a9'::uuid, 'South Korea'),  -- Paju Frontier
    ('369902e6-a983-55ad-b727-8ce10f566c00'::uuid, 'South Korea'),  -- Pocheon Citizen FC
    ('4e44330d-6933-539f-a3d1-6fa61fd06431'::uuid, 'South Korea'),  -- Seongnam
    ('cc199ff8-47b2-5a98-9193-89d53dd78a49'::uuid, 'South Korea'),  -- Seoul E-Land FC
    ('d8f58ab4-f873-5054-ab67-d124806a3a0d'::uuid, 'South Korea'),  -- Suwon
    ('829d4f98-3a80-51fb-9a6d-54381c82db78'::uuid, 'South Korea'),  -- Suwon FC
    ('d9145e99-969a-5333-b71e-778f84829bb1'::uuid, 'South Korea'),  -- Suwon Samsung Bluewings
    ('e21ca68f-7d07-5e39-b428-863a80a6ed4f'::uuid, 'South Korea'),  -- Yeoju FC
    ('73ec2fca-731d-502c-877d-de7d910dff9b'::uuid, 'South Korea'),  -- Yongin
    ('124982c6-a6d9-5f63-8dbc-c0844c51b84c'::uuid, 'South Korea'),  -- Yongin FC
    ('10d262de-8b9b-5a99-861d-7aa840f25de0'::uuid, 'Spain'),  -- AD Ceuta FC
    ('e4a7d2f0-7a47-511e-a0a6-116e868ee6c3'::uuid, 'Spain'),  -- AD Ceuta FC
    ('caa8ddef-0c7e-5e77-9dd0-8121f1d98e1d'::uuid, 'Spain'),  -- AD Torrejon
    ('0de9d5c4-ae51-5fbb-9688-5e6411954fcf'::uuid, 'Spain'),  -- Albacete
    ('58a523be-2dfe-5ac6-838f-8353f4b129df'::uuid, 'Spain'),  -- Albacete B
    ('66c5c896-4b48-5d71-b8ad-4c7f2658e945'::uuid, 'Spain'),  -- Alcorcón
    ('ef988e77-f3eb-5e00-ac72-68fdc0331432'::uuid, 'Spain'),  -- Alcoyano
    ('fa6b68ed-5f62-5dec-ad43-2feb7dd3deaf'::uuid, 'Spain'),  -- Algeciras
    ('7511d362-2d25-5575-9baf-00a21b4ea6be'::uuid, 'Spain'),  -- Almería
    ('ea33e87c-34d9-57b2-8ee3-4d950e0e1c52'::uuid, 'Spain'),  -- Antequera
    ('8135fc04-30ba-53b3-ab01-de3342a7c323'::uuid, 'Spain'),  -- Arenal
    ('b9229389-aaac-55bf-a598-e6ef7db52c00'::uuid, 'Spain'),  -- Arenas Getxo
    ('01d92449-8daa-5024-a262-788d07b8e5b6'::uuid, 'Spain'),  -- Arnedo
    ('dfd7573f-1621-5d6e-8f1e-752649795a58'::uuid, 'Spain'),  -- Arosa SC
    ('411da540-22ae-56bb-85a8-34327f85b9f0'::uuid, 'Spain'),  -- Athletic Club
    ('513d2c72-1b87-5def-92d6-4be9162f5f99'::uuid, 'Spain'),  -- Athletic Club
    ('b58ed649-6ebd-5ad8-b5a2-b981000416da'::uuid, 'Spain'),  -- Athletic Club
    ('430f9c86-bb45-5d2f-bf23-5becb22c0e74'::uuid, 'Spain'),  -- Athletic Club B
    ('b87ef97f-aec2-573b-8459-d04c97b4238d'::uuid, 'Spain'),  -- Athletic Club (W)
    ('e8d94ab3-a3be-5c00-a109-d47e19001da0'::uuid, 'Spain'),  -- Atletic Lleida
    ('ab373dc0-6784-503b-807c-db88e866dcf9'::uuid, 'Spain'),  -- Atletico Albericia
    ('d3793eb6-621c-5fa0-a226-8b430d0511e4'::uuid, 'Spain'),  -- Atlético Astorga
    ('1e1dc9c0-9931-55f5-8abd-0cba2994078f'::uuid, 'Spain'),  -- Atlético Baleares
    ('0dd424d4-9b6b-581f-bcf8-0b683392129d'::uuid, 'Spain'),  -- Atletico Central
    ('4c1f2f47-5bbf-5dc1-bc3e-3b3b3faf0d39'::uuid, 'Spain'),  -- Atlético Madrid
    ('befcc852-4ce1-5872-9a90-3b730fcc578e'::uuid, 'Spain'),  -- Atlético Madrid
    ('3438c576-b70d-5d6b-8c7f-dbdf3cef9063'::uuid, 'Spain'),  -- Atlético Madrid (W)
    ('33e6cce3-a058-5fca-9026-20b41b820993'::uuid, 'Spain'),  -- Atletico Monzon
    ('877345e7-dc84-59bb-88a0-feb44f9a568e'::uuid, 'Spain'),  -- Atlético Tordesillas
    ('b2cd3b75-ced2-5d8e-950d-aa849f35ab80'::uuid, 'Spain'),  -- Barakaldo
    ('92f8e91f-30a6-5a45-a9db-7cca0cc02331'::uuid, 'Spain'),  -- Barbastro
    ('8634bc56-cc60-54ff-a6b8-54733eaf31e5'::uuid, 'Spain'),  -- Barcelona
    ('fc585c03-74e0-5f4a-a3ff-1545da166367'::uuid, 'Spain'),  -- Barcelona
    ('34c9108b-0620-5bff-8ae7-9f6c422c4427'::uuid, 'Spain'),  -- Barcelona (W)
    ('18faf21b-c7a7-5ae8-aed4-75e005acbae6'::uuid, 'Spain'),  -- Bergantiños CF
    ('eb535b7b-9c39-5c37-9a53-80e3b97b5a8b'::uuid, 'Spain'),  -- Burgos CF
    ('2cc8ee9b-c1c9-525f-ae5b-e3eb9f282875'::uuid, 'Spain'),  -- CA Antoniano
    ('441b42b3-34b2-595b-b232-169b5e195ea7'::uuid, 'Spain'),  -- Cabeza del Buey
    ('c2764a3b-98cf-5e92-b458-f53d57cce568'::uuid, 'Spain'),  -- Cacereño
    ('cca0a0ca-891d-59e2-92da-a766fafc9472'::uuid, 'Spain'),  -- Cádiz
    ('d1059717-d91f-5c60-9d5a-b4c9bdbb6e96'::uuid, 'Spain'),  -- Cala Pozuelo
    ('557ac059-02c7-5de0-adbb-bad588fd3da6'::uuid, 'Spain'),  -- CA Osasuna
    ('39768895-82f7-510b-b80c-fcae3a4389f2'::uuid, 'Spain'),  -- Cartagena
    ('12306978-ce8b-5147-816d-f840e208f7cc'::uuid, 'Spain'),  -- Castellón
    ('635ccb2f-45c2-589e-8a5f-856824db4aea'::uuid, 'Spain'),  -- Castellón B
    ('4587f3bd-398f-5ec7-bb35-d8bb797beed2'::uuid, 'Spain'),  -- Castellonense
    ('e29c33be-7031-5c43-9c68-56da0aaaa645'::uuid, 'Spain'),  -- Cayon
    ('f0cbde9d-02ed-5f48-a6b5-812c2d405ec4'::uuid, 'Spain'),  -- CD Atlético Paso
    ('d9854f58-f52b-503d-b6c2-5bbcee350062'::uuid, 'Spain'),  -- CD Badajoz
    ('2233a560-1483-5712-968a-581a03c2ae4a'::uuid, 'Spain'),  -- CD Basconia
    ('0962b611-ce5b-5a12-a466-892851a316cf'::uuid, 'Spain'),  -- CD Coria
    ('a9e737f8-6bc7-5170-819b-748c4858c5e8'::uuid, 'Spain'),  -- CD Estepona
    ('5c3c5103-0171-52be-b679-ad71fc41b25c'::uuid, 'Spain'),  -- CD Extremadura
    ('66a2efd9-02b8-505b-b0ad-ea80241cce8b'::uuid, 'Spain'),  -- CD Guadalajara
    ('bb556cc3-c00b-59b3-b46e-b5740dceab32'::uuid, 'Spain'),  -- CD Mirandés
    ('1a4b8348-9f7b-5089-a492-6c3f1021f097'::uuid, 'Spain'),  -- CD Mostoles
    ('15331db4-e244-5c0a-981d-96f40e0f0166'::uuid, 'Spain'),  -- CD Sietamo
    ('2ed5e3db-fda4-5f67-a11d-6d44dc26e40f'::uuid, 'Spain'),  -- CD Teruel
    ('4a3c3509-d78c-5f1d-8695-7337306a0607'::uuid, 'Spain'),  -- Celta Vigo
    ('ff62e027-15c5-5a1a-974c-8729f5a6600b'::uuid, 'Spain'),  -- Cerdanyola
    ('d9924b08-53c3-5a8e-b205-4155cf96d975'::uuid, 'Spain'),  -- CF Calamocha
    ('ab397c55-754a-5491-87cf-068c975e670e'::uuid, 'Spain'),  -- CF Intercity
    ('a64448b0-9f09-51c0-a987-8204df2fcab2'::uuid, 'Spain'),  -- CF Talavera de la Reina
    ('234f6823-de52-5922-bb4e-4e1f1e991ab4'::uuid, 'Spain'),  -- Cieza
    ('1b04e6f7-84d3-5dfa-aa29-910b4a783da2'::uuid, 'Spain'),  -- Ciudad Lucena
    ('c651c683-7d9e-5c12-8bc6-3efb62827c13'::uuid, 'Spain'),  -- Ciudad Real
    ('7cbe97ca-d6c8-51ec-871f-d6bb06563b01'::uuid, 'Spain'),  -- Colonia M.
    ('1b064f3d-fbb0-52e4-affb-d58538aec734'::uuid, 'Spain'),  -- Compostela
    ('423f9b7a-dea9-5471-8402-97b6a6c048ac'::uuid, 'Spain'),  -- Conquense
    ('60dfa918-e452-516c-8835-065ddc1896a3'::uuid, 'Spain'),  -- Constancia
    ('d5512878-6aae-5ff9-bea0-d19270d733f2'::uuid, 'Spain'),  -- Córdoba
    ('f328c2c9-3b9a-5796-8df0-ab8c41cd6525'::uuid, 'Spain'),  -- Córdoba
    ('2d2a0749-a01e-5c41-9fbb-16070c7c8a45'::uuid, 'Spain'),  -- Coruxo FC
    ('1850afa6-89d0-5a04-99b2-51d5a02ab3b9'::uuid, 'Spain'),  -- CP Parla
    ('37fd5ce4-6c70-5065-9770-9c2e6df1ac8b'::uuid, 'Spain'),  -- Cultural Leonesa
    ('c6b05ab1-6315-57b3-abde-1e3dcefc1566'::uuid, 'Spain'),  -- Dep. A Coruna
    ('804faca5-b5b1-5333-a76e-9b1a8da3c8c0'::uuid, 'Spain'),  -- Deportiva Minera
    ('3c2a5376-d431-5cae-8f58-2c3f0694f4aa'::uuid, 'Spain'),  -- Deportivo Alavés
    ('77799e14-c350-552d-bab3-f13c1f767cb3'::uuid, 'Spain'),  -- Deportivo Alavés
    ('b1195564-215c-532a-aa77-54f09f738254'::uuid, 'Spain'),  -- Deportivo Alavés
    ('a7b9981d-1429-5d2c-87f2-f9a43e6ad723'::uuid, 'Spain'),  -- Deportivo Alavés B
    ('623f9959-4620-557d-af61-298b20f96ef3'::uuid, 'Spain'),  -- Deportivo Alavés (W)
    ('44a69ba9-1153-5701-b09a-3dc32a406dc0'::uuid, 'Spain'),  -- Deportivo de A Coruña (W)
    ('c8083fb5-d1e4-5ed0-bb52-ad79c7ac7748'::uuid, 'Spain'),  -- Don Benito
    ('d0e50c4a-8ba6-54d2-a7f8-3d7168aedeb0'::uuid, 'Spain'),  -- Ebro
    ('1ae0516e-7eda-50be-b567-b3a75769dde8'::uuid, 'Spain'),  -- Eibar
    ('19ca43b4-e5e3-515f-b8d7-de703305a2be'::uuid, 'Spain'),  -- Eibar B
    ('2969f0d4-1731-5a6f-bb7f-450e8c9e2336'::uuid, 'Spain'),  -- Eibar C
    ('82d18031-d5b9-542d-a90d-6b0aef740933'::uuid, 'Spain'),  -- Eibar (W)
    ('8c4534b9-0ded-52c5-b566-8941825ff277'::uuid, 'Spain'),  -- Elche
    ('455b6fe6-6f16-5b58-9412-7b62e6b01c4c'::uuid, 'Spain'),  -- Eldense
    ('bd887c7f-36c8-587b-baa4-342ca82f94cf'::uuid, 'Spain'),  -- Eldense
    ('6807e6fe-d533-5c1e-8e0a-a7f0759adab0'::uuid, 'Spain'),  -- Espanyol
    ('cd2bd6ba-5e34-52b9-89ad-163452ee0b2d'::uuid, 'Spain'),  -- Espanyol
    ('b9110491-712f-54d3-8b99-826fbd99e6de'::uuid, 'Spain'),  -- Espanyol B
    ('59f87b8d-c19e-5dd9-a916-69663854db57'::uuid, 'Spain'),  -- Espanyol (W)
    ('fe6e30eb-25eb-571b-9ded-d1aa188c8fc8'::uuid, 'Andorra'),  -- FC Andorra
    ('c9e3cb5d-3e61-5f7f-b56f-16002500ab62'::uuid, 'Spain'),  -- FC Barcelona
    ('558b5ed1-5ce9-5fd6-be0f-bfda825ebbc0'::uuid, 'Spain'),  -- Getafe
    ('5d2877ce-9b00-5436-bad6-8a866726a59c'::uuid, 'Spain'),  -- Getafe
    ('848323a8-5c90-5309-a704-547dc4293e2c'::uuid, 'Spain'),  -- Getafe B
    ('9bf8b404-49d9-5963-afa2-c563809a4f86'::uuid, 'Spain'),  -- Getafe CF
    ('e9e7efb2-0319-5b25-8855-2fb12cf5f124'::uuid, 'Spain'),  -- Gimnàstic
    ('6df52661-00a9-5078-97bc-4bfc2fae3f6e'::uuid, 'Spain'),  -- Gimnástica Segoviana
    ('e56fd6af-cade-554b-870e-0eb4102bf491'::uuid, 'Spain'),  -- Girona B
    ('e1c56d9a-7bfd-50e2-b043-b760ca623506'::uuid, 'Spain'),  -- Granada
    ('29b27d4b-92d7-5b47-9a9a-6ea4fa34770d'::uuid, 'Spain'),  -- Guadalajara B
    ('33a727ac-dcd6-5fd9-ac98-a9c40ae2f408'::uuid, 'Spain'),  -- Hércules
    ('ec937a23-4762-5719-bbb6-1813dbb97974'::uuid, 'Spain'),  -- Juventud Torremolinos CF
    ('af69159d-6d7c-5181-99a9-42d94f861f4c'::uuid, 'Spain'),  -- La Nucía
    ('7266ecad-ea23-52c1-ad3b-e1c4cbe524ef'::uuid, 'Spain'),  -- Las Palmas
    ('5960e85f-9d50-5b63-ad17-a75eba90e492'::uuid, 'Spain'),  -- Las Palmas B
    ('8df5dbfa-82e5-57c6-9472-146abc344d32'::uuid, 'Spain'),  -- Las Rozas
    ('b1d32798-4709-5011-8a9e-dd9cfdea5a9e'::uuid, 'Spain'),  -- Leganés
    ('958e7734-63c8-5be0-a686-220e351cc565'::uuid, 'Spain'),  -- Leganes B
    ('2384ef94-1bc4-511b-80ee-6e488a82b898'::uuid, 'Spain'),  -- Levante
    ('b3c92ed4-1c90-503c-8577-94ed1045ad3e'::uuid, 'Spain'),  -- Levante
    ('138708a1-8915-5d6b-bd9a-8a67370a67bf'::uuid, 'Spain'),  -- Levante Badalona (W)
    ('029a27f6-c6f5-562f-81b8-7831cb63cd64'::uuid, 'Spain'),  -- L Hospitalet
    ('e1f1a33f-bfbb-52b7-9374-9f4410ce7bda'::uuid, 'Spain'),  -- Linares Deportivo
    ('cc68d15d-3ae9-5e34-9d48-4ffd707ec860'::uuid, 'Spain'),  -- Logroñés
    ('471181b4-8174-5575-bf01-c55b75169dbb'::uuid, 'Spain'),  -- Logroño United (W)
    ('70a95cd7-bad8-5b79-b80c-9ac3ab01b87f'::uuid, 'Spain'),  -- Lorca Deportiva
    ('f9d49c99-81e6-59b1-9acb-8678669a1fc7'::uuid, 'Spain'),  -- Lugo
    ('0a8b8ecf-0c3c-505a-bd2d-6ba817bc4799'::uuid, 'Spain'),  -- Madrid CFF (W)
    ('c49542f4-3ce9-537f-8843-73c54721863d'::uuid, 'Spain'),  -- Málaga
    ('b0c8682a-bae3-5efd-bdfa-02cdb9d2df6d'::uuid, 'Spain'),  -- Mallorca
    ('390e553a-be7f-5538-9bbc-fe255e6d937a'::uuid, 'Spain'),  -- Mallorca B
    ('1bd98312-c13d-53b3-ac3b-10adcd771b7e'::uuid, 'Spain'),  -- Marbella FC
    ('ef21b719-95b5-52a8-84de-f21afe019bc3'::uuid, 'Spain'),  -- Marino Luanco
    ('9179e9c2-b2a1-5967-a911-549de513a221'::uuid, 'Spain'),  -- Martinenc
    ('9d04e1b1-4f1c-5695-9e29-46d784058999'::uuid, 'Spain'),  -- Mérida
    ('a806da57-bb3e-5c66-8e12-3089b6b055b7'::uuid, 'Spain'),  -- Mijas-Las Lagunas
    ('a10cad46-8e9e-5a26-a639-4a07d7325209'::uuid, 'Spain'),  -- Mollerussa
    ('828b09c9-6316-5dba-860a-c19b71ef4301'::uuid, 'Spain'),  -- Montanesa
    ('e01fc6be-626a-57bc-969b-848d813ce49d'::uuid, 'Spain'),  -- Navalcarnero
    ('7b61d7f2-0b5c-57d9-98c1-da1968d26013'::uuid, 'Spain'),  -- Naval Reinosa
    ('94e315d3-e3cb-541d-a589-10e87a2d4d55'::uuid, 'Spain'),  -- Náxara
    ('5dac5404-30d6-561c-be72-2f66474dadd9'::uuid, 'Spain'),  -- Numancia
    ('5f319b03-615e-5162-b82e-26c529d30a7a'::uuid, 'Spain'),  -- Orihuela
    ('bf0c3823-869a-5836-9225-b5f290916bc3'::uuid, 'Spain'),  -- Osasuna
    ('b81f5031-5e2b-537d-9b71-4756d882b1b2'::uuid, 'Spain'),  -- Osasuna B
    ('0286a7b3-a250-5775-a322-1d454b711381'::uuid, 'Spain'),  -- Ourense
    ('585ccaa6-5adf-5b45-8653-5ed6bdaca210'::uuid, 'Spain'),  -- Pasaia
    ('9efa3e94-992b-5ac7-81be-58d8692dfe1f'::uuid, 'Spain'),  -- Peña Sport
    ('dda652ee-7ef6-59bc-a56d-21da27bc2352'::uuid, 'Spain'),  -- Poblense
    ('9e58e642-8868-559b-91c8-418d18ca5c9c'::uuid, 'Spain'),  -- Ponferradina
    ('5d517290-8f06-52e8-ba30-6f03e8914551'::uuid, 'Spain'),  -- Pontevedra
    ('f05f3e44-4f63-5279-9bd2-983ccaac9499'::uuid, 'Spain'),  -- Porreres
    ('d33135fc-3272-5dd0-9d29-3b982155ae23'::uuid, 'Spain'),  -- Portugalete
    ('2779afa4-f84d-5687-838c-db05af69c0d7'::uuid, 'Spain'),  -- Pozuelo de Alarcon
    ('0235aaaf-7f12-5eda-b563-4a90f1126b67'::uuid, 'Spain'),  -- Pueblonuevo
    ('ee8df9eb-17ec-5d90-be95-54b0ad08ac4e'::uuid, 'Spain'),  -- Puente Genil
    ('2331bedc-a2ec-5591-b6e1-51057432c9da'::uuid, 'Spain'),  -- Racing de Ferrol
    ('6bf5bc2a-fba7-5c75-96e4-47423dea6645'::uuid, 'Spain'),  -- Racing Santander
    ('71b248af-d952-5701-acb2-6bd7e5ce8d0b'::uuid, 'Spain'),  -- Racing Santander
    ('8bc36f1c-3702-5256-9b5e-2eb4c7bf2f64'::uuid, 'Spain'),  -- Rayo Majadahonda
    ('88f05af1-538f-5b00-9d6d-ac6babdea151'::uuid, 'Spain'),  -- Rayo Vallecano
    ('9d353407-ee59-5fbf-9c8d-1b618dc73c65'::uuid, 'Spain'),  -- Rayo Vallecano
    ('f632e4c5-fa75-5aa8-a05b-c48413ea330f'::uuid, 'Spain'),  -- Rayo Vallecano B
    ('80393761-1160-5f99-8af6-7915c0ecd97a'::uuid, 'Spain'),  -- RC Deportivo La Coruña
    ('f5c0576f-86d5-54bf-a5c9-287806cc5a38'::uuid, 'Spain'),  -- Real Aranjuez
    ('bbfbf19d-dce8-5a04-bae1-7eac3ddbd8fc'::uuid, 'Spain'),  -- Real Ávila
    ('3ae40e8f-4953-5c6b-9a48-de141dce0e6a'::uuid, 'Spain'),  -- Real Avilés CF
    ('8b7e8b4b-07cf-5afa-9c84-f128b1fc7075'::uuid, 'Spain'),  -- Real Jaén
    ('838d83d1-d082-577c-b1f1-3be13dbd8eb9'::uuid, 'Spain'),  -- Real Madrid
    ('a0528735-0bb6-59e6-9192-8660574d8fce'::uuid, 'Spain'),  -- Real Madrid
    ('b7ee1582-d3d8-5bf2-9229-e24553e6b8ab'::uuid, 'Spain'),  -- Real Madrid
    ('2c1360f0-c1e9-5f04-a1b5-813fc1298ff5'::uuid, 'Spain'),  -- Real Madrid CF
    ('5f5957dc-302e-5cd9-b93c-a4156635ee7f'::uuid, 'Spain'),  -- Real Madrid (W)
    ('6c5b7d5b-ea64-5c1d-b759-3524e3469b3f'::uuid, 'Spain'),  -- Real Murcia
    ('d83dfba7-9645-522b-8344-48ce7037a80d'::uuid, 'Spain'),  -- Real Oviedo
    ('6752770c-0103-5d87-9c71-5a20c430292e'::uuid, 'Spain'),  -- Real Oviedo B
    ('4994b670-c087-57ad-9e7d-ce3721441532'::uuid, 'Spain'),  -- Real Sociedad
    ('0d73e55c-519c-5d9e-b905-db38ada617e3'::uuid, 'Spain'),  -- Real Sociedad B
    ('e2d80d01-1238-5584-9792-95eb60871075'::uuid, 'Spain'),  -- Real Sociedad B
    ('63b2c3d2-7c64-5c7f-9057-ac5ba11fe832'::uuid, 'Spain'),  -- Real Sociedad C
    ('38489881-65d2-5f81-8764-9e194d5edad5'::uuid, 'Spain'),  -- Real Sociedad (W)
    ('98765c5d-a4bf-5cd3-b294-c2ec96abbdc4'::uuid, 'Spain'),  -- Real Unión
    ('a6611184-4fa2-5b9c-8ea3-e3c3919114ec'::uuid, 'Spain'),  -- Real Valladolid B
    ('b6bfe4a3-1823-53f1-a515-b157e15a84a9'::uuid, 'Spain'),  -- Recreativo Huelva
    ('6046c06a-133c-5d60-8f18-b56243bce514'::uuid, 'Spain'),  -- Robres
    ('60479798-f8de-55b7-9049-7418317a891d'::uuid, 'Spain'),  -- RSD Alcalá
    ('24f6058f-015a-5f55-959e-ef2cc9a834aa'::uuid, 'Spain'),  -- R. Union B
    ('4a20ff7d-7301-5b80-80e5-044960f64e43'::uuid, 'Spain'),  -- Sabadell
    ('591d7b5e-57dd-5acd-a936-8c5902be1143'::uuid, 'Spain'),  -- Sabadell
    ('61815c28-d4fe-5727-b854-2872af85db2d'::uuid, 'Spain'),  -- Salamanca CF UDS
    ('99c2cbbe-6a11-593c-8ba7-3132e0475295'::uuid, 'Spain'),  -- San Cristobal CP
    ('3cb96b5b-1815-5440-9d7f-16ecd682b227'::uuid, 'Spain'),  -- San Sebastian Reyes B
    ('2dfdf5cd-72f5-5032-b3aa-adad385dc2d3'::uuid, 'Spain'),  -- Sant Andreu
    ('08a2dba6-a988-59c4-ac73-f045c31af419'::uuid, 'Spain'),  -- SD Amorebieta
    ('afff38a9-75a2-5d78-9b8a-fc4a920ffdec'::uuid, 'Spain'),  -- SD Gernika
    ('6f562d27-c5f7-58e9-b9a9-af33a7739224'::uuid, 'Spain'),  -- SD Huesca
    ('a5634ec5-0cbf-5401-8051-8042b0070eb4'::uuid, 'Spain'),  -- SD Logroñés
    ('04b6136a-0407-5c06-9322-9bca97559677'::uuid, 'Spain'),  -- Sestao
    ('73327b37-1644-5f68-a0ea-9d788a98473f'::uuid, 'Spain'),  -- Sevilla
    ('0ea0637a-b306-57f1-849b-7299cd5f3a97'::uuid, 'Spain'),  -- Sevilla Atletico
    ('2a30821b-db46-5a6a-b52d-d51ffad7e79a'::uuid, 'Spain'),  -- Sevilla FC
    ('780a5f89-bd9c-51ce-92e5-847187226bc3'::uuid, 'Spain'),  -- Sevilla (W)
    ('358f6332-0798-53dd-b142-c89877926064'::uuid, 'Spain'),  -- Siello
    ('f7463e8b-8445-5811-901f-b06823dd9ae4'::uuid, 'Spain'),  -- Sineu
    ('c40c7ce0-f4e4-5136-b8af-ae7e77fd6309'::uuid, 'Spain'),  -- Sporting Gijón
    ('ae0c223d-6037-59a6-8824-fb3b5890e5da'::uuid, 'Spain'),  -- Tamarite
    ('551b2ae1-00cb-5ac4-b958-59a69d8c7cc9'::uuid, 'Spain'),  -- Tenerife
    ('e07f574d-6797-523e-88a2-585292b23d95'::uuid, 'Spain'),  -- Tenerife B
    ('bfa97727-6e89-554c-9a63-70dd1e131c91'::uuid, 'Spain'),  -- Terrassa
    ('63916244-4920-5faa-84b0-1048eed3f48d'::uuid, 'Spain'),  -- Touring KE
    ('59d829be-ee31-517e-9d4a-18e9be71a3f4'::uuid, 'Spain'),  -- Tropezon
    ('0d476c68-f77f-5f12-89ee-a3354e7215d2'::uuid, 'Spain'),  -- Tudelano
    ('7c28b494-b497-58a2-8e5c-ff46d1183220'::uuid, 'Spain'),  -- UCAM Murcia
    ('2be41a9b-1682-548e-9c43-3099463935aa'::uuid, 'Spain'),  -- UD Ibiza
    ('2ec5dc07-6348-560e-b36e-e8659dfb458f'::uuid, 'Spain'),  -- UD Llanera
    ('86b13b6d-03d3-5c59-89d3-06c782e39e94'::uuid, 'Spain'),  -- UD Logroñés B
    ('e2e2ca5f-cca9-5daf-a74c-56ca78398fa5'::uuid, 'Spain'),  -- UD Ourense
    ('27b0ec67-b98c-5ddd-9f72-26151929af98'::uuid, 'Spain'),  -- UD Samano
    ('fa3df076-ea0f-56dc-956d-6e17f10fae02'::uuid, 'Spain'),  -- UD Tamaraceite
    ('00963847-9104-5eab-b378-1a46ada6fa0b'::uuid, 'Spain'),  -- UD Tenerife (W)
    ('b8a61c71-c43d-5fff-8c82-abc23c45b04d'::uuid, 'Spain'),  -- UE Tona
    ('27ea49e1-dd2b-57a4-b37c-3824a81f4002'::uuid, 'Spain'),  -- Union Adarve
    ('3189e0eb-b214-5eb8-8100-52a6b0017a1c'::uuid, 'Spain'),  -- Unionistas de Salamanca
    ('18b1f8a2-3755-518d-9df2-cdf501a4cd79'::uuid, 'Spain'),  -- UP Plasencia
    ('3b629330-105b-50a1-8256-09d8b7a56a20'::uuid, 'Spain'),  -- Utebo
    ('1af0f8ab-4008-5a2f-9d6d-5f8bc1885f82'::uuid, 'Spain'),  -- Valencia
    ('2a4392ef-efaf-5340-baa4-4d2167df2460'::uuid, 'Spain'),  -- Valencia
    ('83ca2277-479b-5578-b4f4-582609c7344d'::uuid, 'Spain'),  -- Valencia B
    ('9cb5281c-4b74-5ed5-af0a-e0a9558a8d5f'::uuid, 'Spain'),  -- Valencia CF
    ('1383a8e8-8a25-5199-a9c8-14488448b8dd'::uuid, 'Spain'),  -- Valencia (W)
    ('2b1b032a-7aa5-5197-94c4-dfeec594c91f'::uuid, 'Spain'),  -- Villarreal
    ('791d2283-cc50-5dc4-91e0-2a8ba525537c'::uuid, 'Spain'),  -- Villarreal
    ('f54a6065-7018-5c78-8086-0a609e268843'::uuid, 'Spain'),  -- Villarreal B
    ('de7c766f-ad63-5974-98b5-e5be5c4f4acc'::uuid, 'Spain'),  -- Vimenor
    ('339d2c2e-6951-5f79-8f8e-bc912a71dfd8'::uuid, 'Spain'),  -- Xerez
    ('4eb4e31a-333e-594b-bd1a-8a7a0eeedab9'::uuid, 'Spain'),  -- Yeclano
    ('9b49dfaa-969b-52f7-b4fa-ad62c89b434a'::uuid, 'Spain'),  -- Zamora
    ('f1bed2a5-80d2-5df0-8c25-4e8038ee5f81'::uuid, 'Sudan'),  -- Al Ahly Merowe
    ('637e4d5e-71cd-5dfd-a9d0-c61348437bfa'::uuid, 'Sudan'),  -- Alamal Atbara
    ('d27ad212-8004-511c-9abe-f378c27481bf'::uuid, 'Sudan'),  -- Al Amir Dongola
    ('8d859be3-fe50-5c85-b54e-056c519ac590'::uuid, 'Sudan'),  -- Al Gash Kassala
    ('dbdef112-626d-5b14-bf3a-d69a0a95718d'::uuid, 'Sudan'),  -- Al Hilal Manaqil
    ('717b1ce0-0cb6-58ea-90cc-ba3cc8f21fca'::uuid, 'Sudan'),  -- Al Merreikh II
    ('98cda610-c77b-568e-8a55-87d985072272'::uuid, 'Sudan'),  -- Al Merreikh Port Sudan
    ('4944a68a-914d-5e62-b348-556ca9289a54'::uuid, 'Sudan'),  -- Al Merrikh El Girba
    ('ad6da8d3-1faf-5a99-a39d-a561caf120f8'::uuid, 'Sudan'),  -- Al Nasr Omdurman
    ('3a73012b-cab6-5e2f-a81f-ffa151d102b3'::uuid, 'Sudan'),  -- Al Saham Ad Damer
    ('e7f2a72f-7c80-5a58-bdd1-602b037136e0'::uuid, 'Sudan'),  -- Al Shorta
    ('654fd7a8-570b-5ad2-b043-c3ef4153f99b'::uuid, 'Sudan'),  -- Umm Mughad
    ('a0dbaef3-2f6d-53a7-9eba-d412146d7a2c'::uuid, 'Sweden'),  -- AFC Malmoe
    ('d68a7382-a241-53b9-beaa-a269446f5017'::uuid, 'Sweden'),  -- AIK
    ('d9924966-5003-5c44-a914-c96625fc3983'::uuid, 'Sweden'),  -- AIK
    ('1f9f341d-f267-557a-8403-684eae1fdbcf'::uuid, 'Sweden'),  -- Ängelholms FF
    ('c02d6afd-7312-51da-a074-709f227e6871'::uuid, 'Sweden'),  -- BK Häcken B (W)
    ('bf7213d1-93e8-5568-9fbe-40784fee61e2'::uuid, 'Sweden'),  -- BK Häcken (W)
    ('0b6fe388-45ac-54f5-81bf-37af4b246b14'::uuid, 'Sweden'),  -- BK Olympic
    ('37da9f4e-5248-5fb1-8f9f-f59809ca4a40'::uuid, 'Sweden'),  -- Brommapojkarna
    ('de8c2ce9-5bc9-5127-a350-3e4012fd248b'::uuid, 'Sweden'),  -- Brommapojkarna
    ('7b4e7e01-c21c-5508-8895-5ef278791eaa'::uuid, 'Sweden'),  -- Dalkurd FF
    ('d80b323e-af63-5d4f-b010-ecac6dd79ba1'::uuid, 'Sweden'),  -- Degerfors
    ('db6fa4b3-0407-5bfa-ac0d-c6e5e3151326'::uuid, 'Sweden'),  -- Degerfors
    ('10354f6e-2e68-5c3c-9e54-49aad6c2acff'::uuid, 'Sweden'),  -- Djurgården (W)
    ('6bf66770-651e-5dc4-9776-116ffa06191a'::uuid, 'Sweden'),  -- Elfsborg
    ('6370ea8d-5bff-5627-b30a-b92f013010e6'::uuid, 'Sweden'),  -- Elfsborg (W)
    ('8cc0154a-33e5-5851-9a74-175f05e61b4f'::uuid, 'Sweden'),  -- Enköping
    ('aac49746-2034-5c9b-a284-06466a13e57e'::uuid, 'Sweden'),  -- Enskede IK (W)
    ('6e304e81-27d8-58f8-9c38-de42cf21eb98'::uuid, 'Sweden'),  -- Eskilstuna United DFF (W)
    ('9f13ef75-dff1-5b1a-a50b-f77450be4a32'::uuid, 'Sweden'),  -- FC Arlanda
    ('f706f637-0be8-5491-8ce1-788ae763b794'::uuid, 'Sweden'),  -- FC Rosengård
    ('c7dd0e7a-0bba-5d84-8f33-cc7caefc5732'::uuid, 'Sweden'),  -- FC Stockholm
    ('1c0c8a37-bc10-55f2-9263-78deabd9c9fc'::uuid, 'Sweden'),  -- GAIS
    ('64420d25-60d9-5f08-9024-f0c9953bdcf6'::uuid, 'Sweden'),  -- GAIS
    ('d0b3f9a5-afa6-5324-9f9d-33232729e5ab'::uuid, 'Sweden'),  -- Gamla Upsala (W)
    ('bfafa0fd-ca94-5683-bdfc-be902aa2415f'::uuid, 'Sweden'),  -- Gefle
    ('cffe4604-5928-5c26-bc48-dd09926e3c54'::uuid, 'Sweden'),  -- GIF Sundsvall
    ('a893c73f-658b-55e0-b5fa-79aa08df76ef'::uuid, 'Sweden'),  -- Hammarby IF (W)
    ('8d6dd91d-15a7-51db-afa2-461f93ad7e8c'::uuid, 'Sweden'),  -- Hässleholms IF
    ('91e17d33-33c0-5d26-b76e-1b7affa30dbc'::uuid, 'Sweden'),  -- Husqvarna FF (W)
    ('d676abc6-d6f4-5b24-a10f-f41b372cf0c3'::uuid, 'Sweden'),  -- IF Karlstad
    ('12ce4086-ba0c-5c93-8ceb-8b79f1d34b7e'::uuid, 'Sweden'),  -- IFK Göteborg
    ('4a9cfb5a-9c3b-5ad3-8787-8cc29f94ed52'::uuid, 'Sweden'),  -- IFK Göteborg
    ('3ec2baee-19e7-5bc6-b904-cde178cda0d1'::uuid, 'Sweden'),  -- IFK Göteborg (W)
    ('1e263e92-e95c-58f1-acd2-0804818b72bc'::uuid, 'Sweden'),  -- IFK Norrköping
    ('91fc3f5d-9f15-5c97-8a1d-54bc158d81fe'::uuid, 'Sweden'),  -- IFK Norrköping (W)
    ('b2749909-e32c-5120-af53-ab14e33df8a1'::uuid, 'Sweden'),  -- IK Oddevold
    ('0ba0cdca-c7e1-5333-beb0-dac89ac4a464'::uuid, 'Sweden'),  -- Jönköping S.
    ('bbe29456-9136-5c3c-845a-b950b0940884'::uuid, 'Sweden'),  -- Kalmar FF
    ('b601da87-72ae-54b2-ad2a-a9bb93acc454'::uuid, 'Sweden'),  -- KIF Örebro (W)
    ('11195d87-f2d6-59f6-a812-34bee3cde798'::uuid, 'Sweden'),  -- Kristianstads DFF (W)
    ('ac2352b4-c41d-5589-9c3e-a027486bc93a'::uuid, 'Sweden'),  -- Landskrona BoIS
    ('ea2a9a93-1536-5a18-8bd1-5caeae52ac44'::uuid, 'Sweden'),  -- Ljungskile
    ('944f0089-12f7-5f64-84e8-411ba182fb0e'::uuid, 'Sweden'),  -- Malmö FF (W)
    ('94f5042a-dc1c-576c-97ec-dbddaccd7d26'::uuid, 'Sweden'),  -- Mjällby
    ('d432ffcf-db93-5495-abb3-22e5d6ec139b'::uuid, 'Sweden'),  -- Mjällby
    ('1f995d37-58e7-5772-849b-d6b28dcada8d'::uuid, 'Sweden'),  -- Norrby
    ('8f02f418-1973-55d4-b0ef-e1a682d500f0'::uuid, 'Sweden'),  -- Örebro
    ('58bb17d7-8127-5624-a3ab-363891737f6a'::uuid, 'Sweden'),  -- Örebro (W)
    ('720cd9d1-727e-5768-bccc-2d8371a278e4'::uuid, 'Sweden'),  -- Örgryte
    ('b2ad157a-ab0c-501e-953f-1fbad8c9ca86'::uuid, 'Sweden'),  -- Östers IF
    ('e3fbb8a1-065b-583d-bad0-a7fbf949a8ef'::uuid, 'Sweden'),  -- Östersunds FK
    ('4a5c82ff-50a5-52ae-8fc5-d4ef34b4380b'::uuid, 'Sweden'),  -- Piteå
    ('19ef04fb-1a46-5753-a512-fc7ecfac5441'::uuid, 'Sweden'),  -- Piteå IF (W)
    ('38ca3198-9c10-5eb5-967e-ed1d6e1c97bb'::uuid, 'Sweden'),  -- Sandvikens IF (W)
    ('0d883795-7c77-5269-9761-6955cecda2e1'::uuid, 'Sweden'),  -- Sirius
    ('ba8d14d2-478a-5c2a-a638-818bd9cfa63f'::uuid, 'Sweden'),  -- Sirius
    ('59d2fcf7-253f-59b4-a0f1-a3d728e6be08'::uuid, 'Sweden'),  -- Skövde AIK
    ('305eccba-044a-5515-b8d5-b1aeed35eff4'::uuid, 'Sweden'),  -- Sunnanå SK (W)
    ('f20794e4-7d00-5b78-b01c-7b81e9690958'::uuid, 'Sweden'),  -- Trelleborgs FF
    ('24617596-9a29-56a3-a2be-0d27445d20bc'::uuid, 'Sweden'),  -- Trelleborgs FF (W)
    ('ce8d2368-3180-5871-9358-7b017d4edf8b'::uuid, 'Sweden'),  -- Utsiktens BK
    ('a426ef9c-435a-5d07-b47f-85a922c9bce1'::uuid, 'Sweden'),  -- Varbergs BoIS FC
    ('0785b3e5-496a-5d8b-b2b9-4128140dbd67'::uuid, 'Sweden'),  -- Västerås SK
    ('6d572259-bfe9-56fd-b258-92240af57074'::uuid, 'Sweden'),  -- Västerås SK
    ('1d4fa284-a305-5d3f-ab1c-9afb6d5e0168'::uuid, 'Sweden'),  -- Växjö DFF (W)
    ('aed4a738-29bb-5699-b99b-949f48c6d26b'::uuid, 'Sweden'),  -- Vittsjö GIK (W)
    ('023e3e92-4f82-59a2-9e38-04e1ef06c124'::uuid, 'Switzerland'),  -- Basel
    ('08db6583-d1fa-5be1-96d6-5b9c2d09f553'::uuid, 'Switzerland'),  -- Bruhl
    ('b10568b2-3b94-5a62-bab8-a8fbe96aebfc'::uuid, 'Switzerland'),  -- Etoile Carouge
    ('ac4524b8-8d5b-598e-9ebe-b5faf4f84619'::uuid, 'Switzerland'),  -- FC Rapperswil-Jona
    ('55d41a72-a31c-5a73-a9bf-291c9351e00c'::uuid, 'Switzerland'),  -- FC Stade Lausanne-Ouchy
    ('10a3b872-6c8a-5bd2-b915-2ddd9d40c3cc'::uuid, 'Liechtenstein'),  -- FC Vaduz
    ('2d8720ea-16e5-597e-8a54-6b1006381665'::uuid, 'Switzerland'),  -- Grasshoppers
    ('0379ac70-c7d3-5916-ba9e-ffa13cc5afbd'::uuid, 'Switzerland'),  -- Kriens
    ('18d41aad-d38d-53c7-a1dd-df413710d800'::uuid, 'Switzerland'),  -- Kriens
    ('221ffde9-3c8e-5b97-b13a-93131744fe70'::uuid, 'Switzerland'),  -- Lugano
    ('5347596d-5a9b-5a4a-bff4-cda5e3a1d9d5'::uuid, 'Switzerland'),  -- Luzern
    ('c2d3d9f5-98aa-5c37-bb22-ab7c3865b4d3'::uuid, 'Switzerland'),  -- Rapperswil-Jona
    ('76977500-7578-53b4-8257-b55e5ae3828a'::uuid, 'Switzerland'),  -- Stade-Lausanne-Ouchy
    ('1ac32a01-0d53-52aa-b8c7-7fed04433cd3'::uuid, 'Switzerland'),  -- Wil
    ('644ba824-4d86-5183-8277-8f084ea5eb5f'::uuid, 'Switzerland'),  -- Winterthur
    ('16c937b1-5513-5821-9cbc-8f723b57f259'::uuid, 'Switzerland'),  -- Xamax
    ('9d208208-d128-55b0-b9ba-a9f7d338c409'::uuid, 'Switzerland'),  -- Xamax
    ('31176a19-0540-56cf-868a-7d060b53f7ad'::uuid, 'Switzerland'),  -- Young Boys
    ('4881c185-9bc4-5782-bdf2-e2f03047f871'::uuid, 'Switzerland'),  -- Yverdon
    ('d6552243-93f1-56f8-866b-bb9ad89a6944'::uuid, 'Switzerland'),  -- Yverdon
    ('ea72f61b-55d8-5957-830e-9c0eb1b2238a'::uuid, 'Tanzania'),  -- Azam FC
    ('52a93fba-3be4-57f7-bc53-ecd014725100'::uuid, 'Tanzania'),  -- Coastal Union
    ('15caf7a2-d477-5c87-be1f-f0ac9a15a4c5'::uuid, 'Tanzania'),  -- Dodoma Jiji FC
    ('658b11e4-091f-5de6-9585-9081dd463b4a'::uuid, 'Tanzania'),  -- Fountain Gate FC
    ('ec68ea59-b542-5d34-8339-38e5ce0b44e6'::uuid, 'Tanzania'),  -- JKT Tanzania
    ('891ca941-f365-5d87-a202-797ad486c3cc'::uuid, 'Tanzania'),  -- Kagera Sugar
    ('e663dd82-0f8b-5ccb-bc55-afe01bd1ee19'::uuid, 'Tanzania'),  -- Mashujaa
    ('bccd0083-11e4-5a13-9495-3e02225aadd0'::uuid, 'Tanzania'),  -- Mbeya City
    ('b04fb4aa-5945-56d8-870a-656711746de2'::uuid, 'Tanzania'),  -- Namungo FC
    ('800a6818-aad0-5333-86a5-6e368b668547'::uuid, 'Tanzania'),  -- Simba SC
    ('416942c0-f351-57cf-9f3d-1fd6e70b51db'::uuid, 'Tanzania'),  -- Singida Black Stars
    ('2daed0f3-3021-56ed-9a64-6002cbef1c8e'::uuid, 'Tanzania'),  -- Young Africans
    ('557d689b-3136-5d4d-bd66-0fd75eb41630'::uuid, 'Thailand'),  -- Ayutthaya United FC
    ('f0066ee2-71f2-515d-9c9b-5f6c0727b1f7'::uuid, 'Thailand'),  -- Ayutthaya United FC
    ('65e2a2f1-d013-5d72-aa5c-b601a19e9029'::uuid, 'Thailand'),  -- Bangkok United
    ('418f1cd5-6c26-5ff6-a34e-b9ee8104eb13'::uuid, 'Thailand'),  -- BG Pathum United
    ('7eeb1d51-6760-5edc-b2a8-073b82d31685'::uuid, 'Thailand'),  -- BG Pathum United
    ('7a0d8ddc-2779-5f68-8ddf-a3a4daac57a8'::uuid, 'Thailand'),  -- Buriram United
    ('c963c6f1-ee25-5d56-b9c0-aca207bc9012'::uuid, 'Thailand'),  -- Buriram United
    ('66e1496d-f9bd-58f7-9a90-124a97647ad0'::uuid, 'Thailand'),  -- Chainat FC
    ('36b77670-7a20-56e0-8e97-419f110e6848'::uuid, 'Thailand'),  -- Chiangrai United
    ('e837f4f0-c986-5466-a1c4-3738a046572d'::uuid, 'Thailand'),  -- Chonburi FC
    ('6b608c53-9eb1-5b1a-a71b-50501f2c19f1'::uuid, 'Thailand'),  -- Kanchanaburi Power
    ('12975062-7b53-50fd-b4f8-4a195c9e8761'::uuid, 'Thailand'),  -- Khonkaen United FC
    ('24816638-c333-527f-851b-a2b6950c6377'::uuid, 'Thailand'),  -- Lamphun Warrior
    ('42ccd15d-f098-5adb-8250-aff42a140e5d'::uuid, 'Thailand'),  -- Mahasarakham Sam Bai Tao
    ('0f35fc7c-5b22-52b5-bbd1-290bad5b4236'::uuid, 'Thailand'),  -- Muang Loei United
    ('8ad4573f-8610-5291-826d-779040997129'::uuid, 'Thailand'),  -- Muang Thong United
    ('cc29f4f7-f61f-5a52-8f1d-651288982a57'::uuid, 'Thailand'),  -- Nakhon Pathom
    ('e60feb98-5774-5ff6-9693-ebdcc921be8a'::uuid, 'Thailand'),  -- Pattani FC
    ('e7323968-bb14-5363-a1e4-28b1de381867'::uuid, 'Thailand'),  -- Pattaya Dolphins United
    ('c62e4fd1-b11f-51f1-812a-1e50ae33f6e8'::uuid, 'Thailand'),  -- Phrae United
    ('57d5f0b7-b8c0-5f49-835c-484a8cf53d25'::uuid, 'Thailand'),  -- Port FC
    ('3dabb249-ea5e-51d6-a0c6-d83567546ce9'::uuid, 'Thailand'),  -- Prachuap FC
    ('5e058e8c-0c3e-59d8-90c5-36c0cdc1d408'::uuid, 'Thailand'),  -- PT Satun FC
    ('24d00c02-1045-5756-8f19-cedf969ffb08'::uuid, 'Thailand'),  -- Rasisalai United
    ('2dee70b1-dbc3-5c94-be81-ab3af30c6ade'::uuid, 'Thailand'),  -- Rasisalai United
    ('a4fabe2b-2a16-51f3-9220-a94b6c79ced8'::uuid, 'Thailand'),  -- Ratchaburi FC
    ('32685903-919c-579a-90bb-8434c87f6d91'::uuid, 'Thailand'),  -- Rayong FC
    ('d6c4addc-e740-5a85-b0ee-b2a0ae5ce6b5'::uuid, 'Thailand'),  -- Rayong FC
    ('9742871e-5c9a-5230-a063-a7c7cfcf1915'::uuid, 'Thailand'),  -- Sisaket United
    ('6190fcdd-3a98-5a83-a619-a7d2a38edb83'::uuid, 'Thailand'),  -- Songkhla United FC
    ('f7f6f193-d8a6-515e-8862-b65a8b0c6cdf'::uuid, 'Thailand'),  -- Sukhothai FC
    ('2c41a80e-4be0-54f2-aba5-55a5a7da0468'::uuid, 'Thailand'),  -- Uthai Thani FC
    ('c5888821-2d7b-501f-99a4-9cf8f4b293d9'::uuid, 'Thailand'),  -- Uthai Thani FC
    ('144ceb74-e374-55c1-b60d-44f15fb529f9'::uuid, 'Thailand'),  -- Uttaradit FC
    ('e6a7b112-be13-5d37-827d-d91d337e1951'::uuid, 'Tunisia'),  -- Ben Guerdane
    ('d22baa6b-9dc9-5a9d-93fe-a4d2ad3daf4b'::uuid, 'Tunisia'),  -- CA Bizertin
    ('816a1f66-c36c-5cea-ae92-35cb0f73d84a'::uuid, 'Tunisia'),  -- Club Africain
    ('2ee4dc6b-6f2e-58e9-bd21-bc7362cdf09f'::uuid, 'Tunisia'),  -- Etoile Métlaoui
    ('505a13a5-9bef-51b7-8a26-bbeb7b756b29'::uuid, 'Tunisia'),  -- PS Sakiet Eddaïer
    ('da370b00-bc52-5764-aafa-eb5a73038202'::uuid, 'Tunisia'),  -- Stade Tunisien
    ('9aabfdf9-a70c-5f03-b2ab-481278366dba'::uuid, 'Tunisia'),  -- Zarzis
    ('3d431263-43a8-5a34-9087-8b41debbe72d'::uuid, 'Turkey'),  -- Adana Demirspor
    ('d9c5150b-a2dc-5e97-a718-14bbe99d4654'::uuid, 'Turkey'),  -- Alanyaspor
    ('142be5ee-93a6-5dec-a2f4-8000ac83dca5'::uuid, 'Turkey'),  -- Amed Sportif
    ('bee2ef5d-99e6-53ce-9614-e502b9532ef0'::uuid, 'Turkey'),  -- Amed Sportif
    ('1cca3433-1bd2-52c6-b569-ba6ed8846465'::uuid, 'Turkey'),  -- Ankaragücü
    ('764495b2-4467-5908-9abd-1c74506f9838'::uuid, 'Turkey'),  -- Ankara Keçiörengücü
    ('ee32f32e-47e8-5223-802f-376e78b5c795'::uuid, 'Turkey'),  -- Antalyaspor
    ('a328c93d-6e46-506d-bce1-5bb1c7f7ee9e'::uuid, 'Turkey'),  -- Bandırmaspor
    ('e1ceb779-0477-5941-a36d-7d26e1f20314'::uuid, 'Turkey'),  -- Bandırmaspor
    ('38b35ed1-8669-55c2-bc51-5dced6564da2'::uuid, 'Turkey'),  -- Batman Petrolspor
    ('ab6b6bbb-bcc6-5c29-9f52-5019cfb402b0'::uuid, 'Turkey'),  -- Bodrum FK
    ('c9d39560-c60a-5598-b4ea-a5c7d3f70b84'::uuid, 'Turkey'),  -- Boluspor
    ('82e4fc38-2e86-574b-a32e-56a4029712c4'::uuid, 'Turkey'),  -- Bursaspor
    ('0fcff3f6-168d-5478-99ba-8e5230fbdd3b'::uuid, 'Turkey'),  -- Denizlispor
    ('1b500b79-1e4b-5c36-a9f5-f439ba6255f3'::uuid, 'Turkey'),  -- Erzurumspor FK
    ('3ea73e6b-adf1-529d-83bd-fdc6640c3156'::uuid, 'Turkey'),  -- Esenler Erokspor
    ('1fc247a1-2805-58aa-b855-2059fea65ed5'::uuid, 'Turkey'),  -- Eyüpspor
    ('27f29c08-b14d-52b5-8245-45bbd0911482'::uuid, 'Turkey'),  -- Fenerbahçe
    ('695bf707-1ae0-5b95-af4b-25e2c6ab7be0'::uuid, 'Turkey'),  -- Fenerbahçe
    ('c3c2c309-6c69-5868-8afb-57e090467e1d'::uuid, 'Turkey'),  -- Galatasaray
    ('722c5c96-56fc-5c4c-b2a2-0f033780235c'::uuid, 'Turkey'),  -- Gençlerbirliği
    ('9fc0266c-e289-56f5-8e70-dc108dce8561'::uuid, 'Turkey'),  -- Gençlerbirliği
    ('a0f35df1-7dd7-5cb9-9193-1dc2fa03a707'::uuid, 'Turkey'),  -- Göztepe
    ('51901901-7033-5b20-91a4-8c95be5c4a18'::uuid, 'Turkey'),  -- Hatayspor
    ('b7d729a5-2a29-5447-9f15-a4218fc63af3'::uuid, 'Turkey'),  -- Iğdır
    ('0fdbb5b2-0231-5d83-9952-0815c9451a3d'::uuid, 'Turkey'),  -- İstanbulspor
    ('52a6813c-5758-5912-860d-dd7ee57ca222'::uuid, 'Turkey'),  -- Kasımpaşa
    ('0ff8eb27-801e-536b-9cd7-c3fad8ee15d6'::uuid, 'Turkey'),  -- Kayserispor
    ('b5037a86-f00d-5d57-9b0e-d37e93f90a4a'::uuid, 'Turkey'),  -- Kayserispor
    ('04a93cad-6d34-5a75-bffa-b913c439a31c'::uuid, 'Turkey'),  -- Malatya
    ('db96c942-399a-55ab-b207-d9facf9f44fd'::uuid, 'Turkey'),  -- Manisa
    ('2fa677b2-bba3-5c5e-881b-b4e4e984a000'::uuid, 'Turkey'),  -- Manisa Futbol Kulübü
    ('335ad244-843a-5e7c-a0e9-8a74d8e9b9f8'::uuid, 'Turkey'),  -- Mardin 1969 Spor
    ('00a75e06-fe08-5e20-adea-cb61c3a12e05'::uuid, 'Turkey'),  -- Nigde Bld.
    ('abb33f77-6b3e-50cf-8abe-26ce04aef35a'::uuid, 'Turkey'),  -- Rizespor
    ('cbc9eeb0-c88e-5d9c-b9d7-1330079c7a4c'::uuid, 'Turkey'),  -- Rizespor
    ('e0c8d07d-b5ed-5957-9df1-f01c1093f16a'::uuid, 'Turkey'),  -- Samsunspor
    ('f6b26133-6b7c-526a-af91-fbab1491e770'::uuid, 'Turkey'),  -- Trabzonspor
    ('66d1d8ef-3d17-520a-afd9-5d99e0e2758f'::uuid, 'Turkey'),  -- Vanspor
    ('12169851-6c3f-5206-857d-a24437c3549f'::uuid, 'Turkey'),  -- Yeni Malatyaspor
    ('e19eb807-287b-5c1b-9a18-3d693ff16574'::uuid, 'Ukraine'),  -- Bukovyna Chernivtsi
    ('113987d0-528b-5dd7-8711-d197a694cd8d'::uuid, 'Ukraine'),  -- Chornomorets Odesa
    ('55871160-f7c0-5f37-97a3-2ca92cf451ae'::uuid, 'Ukraine'),  -- Epitsentr Kamianets-Podilskyi
    ('149044bb-5170-532b-82da-da4b00a52784'::uuid, 'Ukraine'),  -- FC Kharkiv
    ('8d4acfdd-f630-56cc-8a40-c96d685b1ede'::uuid, 'Ukraine'),  -- FC Kolos Kovalivka
    ('df0639a2-ccbe-5f50-b83a-54a9915ad55b'::uuid, 'Ukraine'),  -- Kryvbas
    ('f1355b63-79df-5329-b7b0-07d4f7b0b72a'::uuid, 'Ukraine'),  -- Liviy Bereh
    ('9a690f50-b81c-54b3-9724-cc8e136434e5'::uuid, 'Ukraine'),  -- Obolon Kyiv
    ('10c6d1dd-0faf-570e-8a85-109ce1e4f7a7'::uuid, 'Ukraine'),  -- Polissya Zhytomyr
    ('26080a61-a0d2-58c1-b0c2-d29da67c6fcc'::uuid, 'Ukraine'),  -- Zorya
    ('62524e67-a17b-53da-b0c3-ea603c877ab6'::uuid, 'United Arab Emirates'),  -- Ajman
    ('88c18aa3-d381-5061-be51-c173305c62f9'::uuid, 'United Arab Emirates'),  -- Al Ain
    ('f8c946d3-825d-576d-b5c7-f5b67a14331f'::uuid, 'United Arab Emirates'),  -- Al-Ain
    ('ed9be273-eede-56a8-aeb4-6058418723bb'::uuid, 'United Arab Emirates'),  -- Al Dhafra
    ('0080e507-56ac-5061-9ea4-ffe2f24afcb8'::uuid, 'United Arab Emirates'),  -- Al Jazira
    ('4ba2c2c9-027e-5dbc-9b91-e777d0eb32bf'::uuid, 'United Arab Emirates'),  -- Al-Jazira
    ('8a456fa3-7b56-51ce-9e51-274c59649d4b'::uuid, 'United Arab Emirates'),  -- Al Nasr
    ('35e8d24c-8099-5479-b61e-3a324eb063f8'::uuid, 'United Arab Emirates'),  -- Al-Nasr SC
    ('d8131031-fda8-54b9-b5a3-bd6089c8a2b0'::uuid, 'United Arab Emirates'),  -- Al Wahda
    ('a75b0fe5-cffa-5c88-bb88-f56fbb770857'::uuid, 'United Arab Emirates'),  -- Al Wasl
    ('5f42d243-b455-5e55-a092-dbba153399cc'::uuid, 'United Arab Emirates'),  -- Al-Wasl
    ('238651a6-c73a-5449-9c7e-573981d282f0'::uuid, 'United Arab Emirates'),  -- Bani Yas
    ('65d60278-c632-5585-9258-bc28d83b2313'::uuid, 'United Arab Emirates'),  -- Dubai United
    ('32fa221a-9111-5b4d-8373-27f87707ebc2'::uuid, 'United Arab Emirates'),  -- Hatta
    ('c606374f-2957-5723-a1cb-2bdd32e7b150'::uuid, 'United Arab Emirates'),  -- Hatta
    ('1a2b4871-9737-5f3d-bc1a-10f9f058df88'::uuid, 'United Arab Emirates'),  -- Kalba
    ('ccd618a4-f2f6-553f-bcb8-9e8b27488bb9'::uuid, 'United Arab Emirates'),  -- Kalba FC
    ('2656916f-1ed6-52f8-aca8-00f6220bc822'::uuid, 'United Arab Emirates'),  -- Khorfakkan
    ('72798876-7bc4-574c-af52-560f686e671b'::uuid, 'United Arab Emirates'),  -- Khorfakkan
    ('2fd1d6f6-e712-595a-9eac-bad425f40af8'::uuid, 'United Arab Emirates'),  -- Shabab Al Ahli
    ('bd507988-6aca-5771-97f3-ab5b7997fc47'::uuid, 'United Arab Emirates'),  -- Sharjah
    ('a91d7e70-3339-5e43-b0d0-bc3f1ccaa33c'::uuid, 'United Arab Emirates'),  -- Sharjah Cultural Club
    ('5a2cd13c-a375-5a3a-ad5a-672cc4a17bdd'::uuid, 'United Arab Emirates'),  -- United FC
    ('41aa31ff-1400-5e1f-8ef3-8c2f46837ba8'::uuid, 'Uruguay'),  -- 18 de Julio de Fray Bentos
    ('1210a118-f2a2-5984-b371-c54bb675e280'::uuid, 'Uruguay'),  -- Albion
    ('66dbdc96-5a9f-5ae2-9387-922006e375cf'::uuid, 'Uruguay'),  -- Atenas
    ('919841cc-f983-5d6c-a658-2ee6a7206f0a'::uuid, 'Uruguay'),  -- Atletico Bella Vista
    ('4982247c-7b46-5d03-b948-b7a1fdf32ca6'::uuid, 'Uruguay'),  -- Boston River
    ('3a0f887c-9eb6-53f5-ac0f-2bc8438e31a6'::uuid, 'Uruguay'),  -- Central Español
    ('279b32a0-b6af-55be-aa45-2fffc9a7a21d'::uuid, 'Uruguay'),  -- Cerrito
    ('b8d70bdb-615d-5bbd-8085-e3e89b16c72b'::uuid, 'Uruguay'),  -- Cerro
    ('e879ab7f-1051-5f9d-8dab-652fb9f44c15'::uuid, 'Uruguay'),  -- Cerro Largo
    ('fc4c987f-26a5-5596-8aa5-fc514009a547'::uuid, 'Uruguay'),  -- Club Atletico Peñarol
    ('4ed06ae6-46fc-5b51-9778-5cf5c24a1f13'::uuid, 'Uruguay'),  -- Club Atlético Progreso
    ('ff92560a-cc07-5055-92c5-4d1b75f37aa9'::uuid, 'Uruguay'),  -- Danubio
    ('73a853aa-6f08-58e9-a109-76dc1a532c61'::uuid, 'Uruguay'),  -- Defensor Sporting
    ('97395ca4-4a45-5603-8d29-6865bb8c6902'::uuid, 'Uruguay'),  -- Deportivo Maldonado
    ('21dbcb35-df54-542b-b3f1-0e091d946608'::uuid, 'Uruguay'),  -- Fénix
    ('2e59580c-ec3e-5a48-8ec6-a11f520d77ab'::uuid, 'Uruguay'),  -- Huracan FC
    ('f44188db-b530-5df9-ad7a-f9fa292c3065'::uuid, 'Uruguay'),  -- Juventud de las Piedras
    ('f94ea0be-311d-5214-9f22-7aad4ec77976'::uuid, 'Uruguay'),  -- Liverpool FC
    ('0ebe0842-0359-514c-875e-517e3bbf27c4'::uuid, 'Uruguay'),  -- Miramar Misiones
    ('4c103385-7414-50a4-a5a4-1ba425034327'::uuid, 'Uruguay'),  -- Montevideo City Torque
    ('5e291462-fd23-5c18-8867-2d98e1ff224f'::uuid, 'Uruguay'),  -- Montevideo Wanderers
    ('2aaf714d-60f0-5001-9f46-ee58acc09e23'::uuid, 'Uruguay'),  -- Nacional
    ('4cd2183b-8ef7-5e02-8d89-107109b746f1'::uuid, 'Uruguay'),  -- Oriental
    ('08f145aa-5522-52b2-be83-b591c5f07266'::uuid, 'Uruguay'),  -- Paso de la Arena
    ('fce5f15c-1896-5110-914b-8021a6de0498'::uuid, 'Uruguay'),  -- Paysandú
    ('22958e6c-cc01-57ad-bb34-261163268204'::uuid, 'Uruguay'),  -- Piriapolis FC
    ('361ab837-0f9f-54de-a285-3d2804cf1b92'::uuid, 'Uruguay'),  -- Racing
    ('cfc37aaf-32a5-555b-ad11-213de9350428'::uuid, 'Uruguay'),  -- Rentistas
    ('4beb6d6a-0a81-596d-aa59-a9f689567ab7'::uuid, 'Uruguay'),  -- Rio Negro San Jose
    ('70f054a9-ff79-5047-9d3a-ed9ee5f017a0'::uuid, 'Uruguay'),  -- River Plate
    ('5b7d7902-469b-5b9c-948c-912c98803176'::uuid, 'Uruguay'),  -- Tacuarembo FC
    ('1234da0b-349e-5700-9bdd-8ef06482998c'::uuid, 'USA'),  -- Angel City FC (W)
    ('3dbf2058-3038-5d18-a256-8b0a9ea8078c'::uuid, 'USA'),  -- Athletic Club Boise
    ('890fa910-275a-5a3e-9f06-78e34a0332d4'::uuid, 'USA'),  -- Atlanta United
    ('ca73cae8-b2fb-53f3-ba74-98b377c5fb13'::uuid, 'USA'),  -- Atlanta United 2
    ('1be50808-b52f-50e6-8dec-faa63562a997'::uuid, 'USA'),  -- Austin FC
    ('97ddc54f-2b3f-524b-a03b-e6015fadf1bb'::uuid, 'USA'),  -- Birmingham Legion
    ('793a8ed0-9741-57b9-8bda-9e8418756bc1'::uuid, 'USA'),  -- Boise
    ('afa21d3d-1957-544a-84c8-dcadfbc82f74'::uuid, 'USA'),  -- Boston Legacy FC (W)
    ('12b527a3-3da2-50fa-be3a-fc9b6611b9b1'::uuid, 'USA'),  -- Brooklyn
    ('4714a3c0-c276-5e2e-be53-4adc51291538'::uuid, 'USA'),  -- CF Montréal
    ('79f5f5c6-baa6-5c00-87f3-5efc91eb6c22'::uuid, 'USA'),  -- Charleston Battery
    ('b23099f8-f291-5e22-a139-da34723ed0c9'::uuid, 'USA'),  -- Charlotte FC
    ('82d9401b-b659-50e1-ad47-fde4e3b2ab96'::uuid, 'USA'),  -- Charlotte Independence
    ('ddff4d3a-7f65-55c1-9cc7-e73bd2fb14bc'::uuid, 'USA'),  -- Chattanooga
    ('253f9051-707c-5819-b305-9f8d55ba3974'::uuid, 'USA'),  -- Chattanooga Red Wolves
    ('91f3c1f2-6d7a-5502-9764-287106622b6b'::uuid, 'USA'),  -- Chicago Fire FC
    ('2713f1f0-88bc-5b5f-a7d8-69742e329375'::uuid, 'USA'),  -- Chicago Stars (W)
    ('b5b439f7-7455-5dc7-ba00-326cf07fbc13'::uuid, 'USA'),  -- Colorado Rapids
    ('91a7101f-7d2c-5f2e-864e-ec0d6b9bf297'::uuid, 'USA'),  -- Colorado Springs Switchbacks FC
    ('2f31ef90-8520-57be-8241-bec59668f762'::uuid, 'USA'),  -- Columbus Crew
    ('a47ae943-f2ab-532b-92de-d2913f423076'::uuid, 'USA'),  -- DC Power FC (W)
    ('93b93c55-1d4d-59aa-a798-34d9e5c63cf1'::uuid, 'USA'),  -- DC United
    ('8c51ee19-b98e-52f2-8296-3bb30634afe0'::uuid, 'USA'),  -- Denver Summit FC (W)
    ('2ebf0806-a84f-58cd-84b2-d4a663e86119'::uuid, 'USA'),  -- Detroit City
    ('485bfe26-4b40-5cc7-a0d4-3ffe70a27832'::uuid, 'USA'),  -- FC Cincinnati
    ('009cb4e8-10ea-51b9-9501-3272da618c66'::uuid, 'USA'),  -- FC Dallas
    ('766b230b-b128-5884-b6b9-6d1be58822b7'::uuid, 'USA'),  -- Forward Madison
    ('a9b8ef35-f9d7-50e8-80e9-f5e3399f3bbf'::uuid, 'USA'),  -- Gotham FC (W)
    ('0029bf61-02a0-5991-8feb-be0545b8d2be'::uuid, 'USA'),  -- Greenville Triumph SC
    ('45119615-6ca8-51c5-9975-325354d9d3d0'::uuid, 'USA'),  -- Hartford Athletic
    ('6cf47fd1-72bf-5cc4-a3cd-ea9b8d39c61c'::uuid, 'USA'),  -- Houston Dash (W)
    ('3ffc5ec0-0d5f-561b-9e7c-eaa5a73daef3'::uuid, 'USA'),  -- Houston Dynamo FC
    ('624481be-3c28-505d-a33b-6964cbb991cc'::uuid, 'USA'),  -- Inter Miami CF
    ('719855ba-8779-56ed-b0c3-297c7f706342'::uuid, 'USA'),  -- Kansas City Current (W)
    ('0796cdbe-fa0b-566e-a1a1-19e3ac3c7084'::uuid, 'USA'),  -- LA Galaxy
    ('6ef95cd6-6a3d-563e-8d3a-f368b5245f02'::uuid, 'USA'),  -- LA Galaxy
    ('f04806c8-22be-50f8-99cc-0fa42dc33270'::uuid, 'USA'),  -- Los Angeles FC
    ('e55abef8-958a-50b6-9be0-7e07e202c691'::uuid, 'USA'),  -- Los Angeles II
    ('21e642d0-e82e-5f89-8be0-cfa8c6466aa6'::uuid, 'USA'),  -- Loudoun United
    ('ac7d4d3b-4ad3-5e1b-bdef-3864f2c88d9e'::uuid, 'USA'),  -- Louisville City
    ('aaad98a5-8b69-5fe8-bfb7-a4fa3a7b1efa'::uuid, 'USA'),  -- Memphis 901 FC
    ('8aa8d861-65de-5fa7-a813-022b1b7d0e2a'::uuid, 'USA'),  -- Miami
    ('313006a4-b7dd-504e-a733-c929ad47ba40'::uuid, 'USA'),  -- Minnesota United
    ('0b74ae0f-f9d6-5c49-9d44-ce809a5c9607'::uuid, 'USA'),  -- Nashville SC
    ('666977eb-2237-5e29-bd75-0cbb453e7030'::uuid, 'USA'),  -- New England Revolution
    ('15115faf-9158-593a-a340-79c141ad0225'::uuid, 'USA'),  -- New York City FC
    ('46156cf9-5dbd-5eb5-9290-4fb81716076a'::uuid, 'USA'),  -- North Carolina Courage (W)
    ('0de274f3-2fb7-5cda-bc5a-358b22b0db6c'::uuid, 'USA'),  -- Orlando City
    ('92559bde-5c00-58ae-b06a-f9f0b6ec3429'::uuid, 'USA'),  -- Philadelphia Union
    ('617026dd-a15d-5788-bd8b-ac343e9a099a'::uuid, 'USA'),  -- Pittsburgh Riverhounds
    ('f7c8335a-ba49-512c-9bf8-0e1a7e173a32'::uuid, 'USA'),  -- Portland Thorns (W)
    ('8b584739-0d61-5889-9936-c66399cb3458'::uuid, 'USA'),  -- Portland Timbers
    ('4aad4d51-ef49-579c-b41b-ccee5d79c00a'::uuid, 'USA'),  -- Racing Louisville (W)
    ('a4e6a1f1-aeaa-5e12-ab55-620fc97c530b'::uuid, 'USA'),  -- Real Salt Lake
    ('9c0df014-c7a4-5ae0-8d5c-12d87e7641bc'::uuid, 'USA'),  -- Red Bull New York
    ('ea84924b-27a9-549f-b08c-03225f551dca'::uuid, 'USA'),  -- Red Bull New York
    ('87af4abf-ec16-50a6-8e8c-2b9453267352'::uuid, 'USA'),  -- Red Bull New York  II
    ('78cad674-3b71-5157-ae0c-9fa7548c2c04'::uuid, 'USA'),  -- Rhode Island
    ('48d6592f-0530-5742-9007-f9237e556caf'::uuid, 'USA'),  -- Rio Grande Valley FC
    ('929b4a19-565f-5cb9-841f-52979c1e04d6'::uuid, 'USA'),  -- Sacramento Republic FC
    ('3a10a1ba-2aac-5efc-ab1f-974caf60e099'::uuid, 'USA'),  -- San Diego FC
    ('4fc95f3e-4f32-51e8-b4b8-0b7a1ba76625'::uuid, 'USA'),  -- San Diego FC
    ('e7c30b01-5d29-5a6a-bf8a-808656d1a301'::uuid, 'USA'),  -- San Diego Loyal SC
    ('6fec1adb-4e71-50bd-9750-4cead9c11a41'::uuid, 'USA'),  -- San Diego Wave FC (W)
    ('95a44adc-6894-5f93-b8a1-bf72efe1afce'::uuid, 'USA'),  -- San Jose Earthquakes
    ('85c24950-bc28-5c86-bbc3-d6b525b9d454'::uuid, 'USA'),  -- Seattle Reign FC (W)
    ('60069f85-401f-5738-95bb-e605644e8a02'::uuid, 'USA'),  -- Seattle Sounders FC
    ('ea4bbe11-c8db-5f2f-9228-bd93e9c104bb'::uuid, 'USA'),  -- Sporting JAX
    ('cdd4bf36-991d-5d6d-838a-33aaed99affd'::uuid, 'USA'),  -- Sporting JAX (W)
    ('be0a9708-88bb-5f69-9176-b0c731808f3e'::uuid, 'USA'),  -- Sporting Kansas City
    ('50c693cc-5f1c-5bc0-b8d1-d7540396f046'::uuid, 'USA'),  -- St. Louis City
    ('e17c2bdf-9d0d-5bc0-8d41-a4124e4e2a57'::uuid, 'USA'),  -- St. Louis City
    ('ed4d71c5-d6c2-5ddb-8b1c-8389933ed3e9'::uuid, 'USA'),  -- St. Louis City
    ('4fb703de-3bbb-5148-ad06-232e7605466d'::uuid, 'USA'),  -- Tampa Bay Rowdies
    ('d2be20e6-065f-56e4-8f92-ed08eafeb483'::uuid, 'Canada'),  -- Toronto FC
    ('0ead8ab8-72f3-5f58-aa28-82f3ca1d051c'::uuid, 'USA'),  -- Utah Royals (W)
    ('12ac621f-e14c-54d3-9b5e-00643b048501'::uuid, 'Canada'),  -- Vancouver Whitecaps
    ('e134df90-03b1-5949-8988-86adf4d1a91b'::uuid, 'USA'),  -- Ventura County FC
    ('94846e0b-6933-5055-b168-eddeff2bc49d'::uuid, 'USA'),  -- Washington Spirit (W)
    ('e398b4e2-1010-51c7-8195-ef763fecd355'::uuid, 'Uzbekistan'),  -- AGMK
    ('bf712fd4-b997-5070-9c3e-2a24ea54df34'::uuid, 'Uzbekistan'),  -- Andijon
    ('d349698d-5088-5f63-9fc0-effbbdbd27f1'::uuid, 'Uzbekistan'),  -- Bunyodkor Tashkent
    ('1d987d1f-6c44-539c-9a74-0101b0f22a08'::uuid, 'Uzbekistan'),  -- Buxoro
    ('5fcc5dcf-e638-5f68-929f-b9c5daca9d84'::uuid, 'Uzbekistan'),  -- Dinamo Samarkand
    ('913138ec-ef7a-52ad-81bb-147daee83270'::uuid, 'Uzbekistan'),  -- Kokand 1912
    ('8763b04a-e5bb-5627-8c66-9ae5996c3689'::uuid, 'Uzbekistan'),  -- Lokomotiv Tashkent
    ('2006c619-1aab-5594-97f8-ebfa4b0d557a'::uuid, 'Uzbekistan'),  -- Mashal Muborak
    ('876a0f32-6779-5596-a3eb-5c93edbaae76'::uuid, 'Uzbekistan'),  -- Nasaf Qarshi
    ('60752c2d-52df-5c5a-89ed-24cea8378c85'::uuid, 'Uzbekistan'),  -- Navbahor Namangan
    ('a4783c02-1519-5830-bc65-913c2b096f69'::uuid, 'Uzbekistan'),  -- Neftchi Fargona
    ('5576222c-3f25-5b82-9c1e-115c3214a1f8'::uuid, 'Uzbekistan'),  -- Pakhtakor Tashkent
    ('c8ae45ce-c2cf-5d6a-88f1-1cdf11246388'::uuid, 'Uzbekistan'),  -- Qizilqum Zarafshon
    ('929f1040-bda8-55b9-b275-40c556fa9abe'::uuid, 'Uzbekistan'),  -- Sogdiana
    ('79580cf6-d5cb-5bf9-9527-1097776be750'::uuid, 'Uzbekistan'),  -- Surkhon-2011
    ('d2a65540-073e-5f8c-8ca6-c6667a4017da'::uuid, 'Uzbekistan'),  -- Xorazm
    ('1501b6ae-2dc0-5f99-a413-23ab821dadef'::uuid, 'Venezuela'),  -- Deportivo La Guaira
    ('1533c292-444f-50d2-a80e-fefdfe7d8c59'::uuid, 'Venezuela'),  -- Deportivo Táchira
    ('c3a6ab53-4bd9-533f-ab2a-1b2ac237b7e9'::uuid, 'Venezuela'),  -- Deportivo Táchira
    ('99221687-3130-5c82-a1ee-688a804b7577'::uuid, 'Venezuela'),  -- Metropolitanos
    ('031be691-00f0-5ce2-a0b8-c993ba4911cd'::uuid, 'Venezuela'),  -- Monagas SC
    ('a0cadbcf-01c4-5be1-8f0a-959facdbc840'::uuid, 'Venezuela'),  -- Portuguesa
    ('b0fc9e2d-5b36-5428-bda6-82cd7f51fe42'::uuid, 'Vietnam'),  -- Bac Ninh
    ('049663e5-938d-57e5-9401-4e2550537449'::uuid, 'Vietnam'),  -- Bình Định
    ('6bb6ae3a-b06d-5514-a704-8eb99f6a9be1'::uuid, 'Vietnam'),  -- Công An Hà Nội
    ('d123373e-81ab-59a0-8dc2-bb6ccdd510aa'::uuid, 'Vietnam'),  -- Cong An Ho Chí Minh City
    ('fa5d2169-c3b2-589f-8f7b-cbe2d98976ed'::uuid, 'Vietnam'),  -- Da Nẵng
    ('a50c9ac0-676a-5717-944b-fbb8bdd5ab76'::uuid, 'Vietnam'),  -- Hải Phòng
    ('34b429e7-6377-555a-bcba-2daf6107faf6'::uuid, 'Vietnam'),  -- Ha Nội FC
    ('03b4e0e2-9559-528e-8308-f68137388cd5'::uuid, 'Vietnam'),  -- HCM City
    ('311336cc-9a85-5a52-afbe-9094040cf7ea'::uuid, 'Vietnam'),  -- Hoàng Anh Gia Lai
    ('00820034-5435-5e32-8295-b70ef8bf727a'::uuid, 'Vietnam'),  -- Khanh Hòa FC
    ('a5f4ab58-c479-5c16-9a2c-231e2eb06c5d'::uuid, 'Vietnam'),  -- Nam Định
    ('b749670a-162c-5997-bb88-dccf726109da'::uuid, 'Vietnam'),  -- QNK Quang Nam
    ('97561e78-7d09-50b2-b759-c72875b4782f'::uuid, 'Vietnam'),  -- Song Lam Nghe An
    ('901c6076-ddd3-5b8c-b8c0-6a3184d502e9'::uuid, 'Vietnam'),  -- Thanh Hòa FC
    ('e18c0f60-73b6-5316-909e-b8cb3211bb36'::uuid, 'Vietnam'),  -- Viettel
    ('379746b4-d148-5a3a-91f5-81a17d5fd62d'::uuid, 'Wales'),  -- Airbus UK Broughton
    ('a471120c-03dd-5349-bc27-d0107bfc94c6'::uuid, 'Wales'),  -- Ammanford
    ('3bf1e7dc-7385-5dae-90ac-c3dc9ff63b9c'::uuid, 'Wales'),  -- Briton Ferry Llansawel
    ('bc41935f-ca4f-50c0-9801-8a0640f316a4'::uuid, 'Wales'),  -- Caernarfon
    ('f8f25780-a99a-5b2c-a54e-0e9da7da1652'::uuid, 'Wales'),  -- Cambrian United
    ('71be8b28-41ec-5668-817c-36e3a735dea9'::uuid, 'Wales'),  -- Cardiff City W
    ('237855be-fa0d-57a2-ae5f-b57b166af1c9'::uuid, 'Wales'),  -- Cardiff Met FC
    ('78236072-1b7a-5f6b-9967-432faa76f7c6'::uuid, 'Wales'),  -- Cardiff Met. W
    ('59407980-284a-5bb0-a100-b5152bc25e8d'::uuid, 'Wales'),  -- Colwyn Bay
    ('9c9d7cb1-3e47-5e4b-9f3f-fb9be73a4627'::uuid, 'Wales'),  -- Connah's Quay Nomads
    ('f76a2578-6346-5acf-87bb-ace078476307'::uuid, 'Wales'),  -- Flint Town United
    ('18db98d9-7691-528f-bb37-5dbe595a148c'::uuid, 'Wales'),  -- Haverfordwest
    ('8ec4dd4b-3c5e-5f18-8b74-6c737d87dcac'::uuid, 'Wales'),  -- Holywell Town
    ('fdbbeca0-786c-5288-9c00-c9ae3f9ffea4'::uuid, 'Wales'),  -- Llandudno FC
    ('6d6ea17a-48b3-54c9-9334-2f941c0455a7'::uuid, 'Wales'),  -- Swansea W
    ('7658a25e-aeeb-56a3-837e-d4d07d6a200e'::uuid, 'Wales'),  -- The New Saints
    ('2916f23b-4162-5c2c-855f-b18d97d8342e'::uuid, 'Wales'),  -- Trefelin BGC
    ('b2ac543c-7a4b-5283-8ea3-db3a93981953'::uuid, 'Wales')  -- Wrexham W
) AS v(team_id, country)
WHERE t.team_id = v.team_id
  AND (t.country IS NULL OR btrim(t.country) = '');

-- +goose Down
-- Data-only country backfill; down migration intentionally omitted to avoid clearing valid countries.
SELECT 1;
