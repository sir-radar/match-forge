-- matchforge-release: {"effect": "DATA_MUTATION", "previous_build_compatible": true, "reason": "Corrects the country of 393 product team records from the placeholder World to the one country whose domestic competitions they play in. Only rows still holding World change. No team ID, alias, mapping, fixture, merge, prediction or settlement row changes; identity comparisons treat World as no evidence, so no merge decision depends on the old value."}
-- +goose Up

-- A product team keeps the country it was created with, and these were first recorded
-- from a feed filed under World (club friendlies, continental cups). Each listed team
-- plays, in fixtures or history, in competitions of exactly one country besides
-- continental and international ones, and every provider alias that names a country
-- agrees with it. Left out (operating database, 2026-12-14): teams with no domestic
-- competition, teams in two countries' competitions, a Welsh club in an English
-- competition, a team whose continental cups contradict its league, and teams whose ID
-- is derived from their name and country (openfootball, football_data_uk), which native
-- continuity re-derives from the stored country.
UPDATE football.product_teams t
SET country = v.country, updated_at = statement_timestamp()
FROM (VALUES
    ('61bdfb40-12ae-5261-a597-8531529ae32c'::uuid, 'Albania'),  -- FK Kukesi
    ('2c88fda8-ace6-5214-a29f-1eb689d3f4cd'::uuid, 'Albania'),  -- Partizani
    ('665f387e-d0e2-5f4c-b92f-d0b453fd8b62'::uuid, 'Albania'),  -- Teuta Durrës
    ('72890e3a-8217-57e6-91ce-601534cfeee6'::uuid, 'Andorra'),  -- Inter Club d'Escaldes
    ('2c5914dd-bc9f-5c6e-9372-27e99a27b7c1'::uuid, 'Andorra'),  -- UE Santa Coloma
    ('bded9ee7-f354-58c9-b986-85792734ae2c'::uuid, 'Armenia'),  -- Ararat
    ('35185df7-f3bb-578a-8c5e-3d6528b19b19'::uuid, 'Armenia'),  -- Ararat-Armenia
    ('4d0e19b9-11ea-5c8a-bfea-bdd32ff72dc7'::uuid, 'Armenia'),  -- FC Noah
    ('b9e8c21f-338b-5697-9349-c7a4af7a981f'::uuid, 'Armenia'),  -- Pyunik Yerevan
    ('b812bd72-755e-50fd-8356-28033d8760b7'::uuid, 'Australia'),  -- Adelaide United
    ('1b2bc586-6b8f-51c2-b2cb-acd3e072441a'::uuid, 'Australia'),  -- Newcastle Jets
    ('d56208ba-e947-5866-b132-45b8bead0aa2'::uuid, 'Australia'),  -- Perth Glory
    ('d2570d99-0297-5793-aeb6-11cd7506b2af'::uuid, 'Australia'),  -- Sydney
    ('d867b8b7-1c71-5529-a50d-0cbc342a4143'::uuid, 'Austria'),  -- Admira Wacker
    ('d2dcfdec-745a-59f8-801a-4bd58a9b8f63'::uuid, 'Austria'),  -- Austria Lustenau
    ('ea7a791a-61a9-50c8-9f91-b2d9071bfebd'::uuid, 'Austria'),  -- Austria Salzburg
    ('fc989da8-48d1-5e18-ab6f-5e39c484d6ee'::uuid, 'Austria'),  -- Austria Vienna
    ('ec7c05fb-a7e9-5ded-a337-988ba0662375'::uuid, 'Austria'),  -- FC BW Linz
    ('4bbeeb4b-567a-5f87-a39d-8d9ecb1934cb'::uuid, 'Austria'),  -- First Vienna
    ('eaf9d07e-50bd-58b6-9631-389641748261'::uuid, 'Austria'),  -- Floridsdorfer AC
    ('ba4a2fca-9189-588d-8845-7ed2b4ed3bc6'::uuid, 'Austria'),  -- Grazer AK
    ('a0442c2b-9321-520f-b4b3-336a14a49c92'::uuid, 'Austria'),  -- Kalsdorf
    ('95a6692b-0040-5f40-ab9c-861858849b4e'::uuid, 'Austria'),  -- Lask Linz
    ('c087bd67-8e59-5096-841e-343c4a2463c5'::uuid, 'Austria'),  -- Red Bull Salzburg
    ('161adf16-057d-5c08-99af-fc6c6193f45b'::uuid, 'Austria'),  -- Ried
    ('789ea9cb-87a7-5c24-a183-fdf26442b7c8'::uuid, 'Austria'),  -- SKU Amstetten
    ('dcfe413e-d9c2-5dc7-8723-018e695a33fe'::uuid, 'Austria'),  -- St. Pölten W
    ('eb4357a5-41a6-5b92-81f7-90483fc3a935'::uuid, 'Austria'),  -- Sturm Graz
    ('e1f459b2-9eff-5065-a38a-e21d6b98b740'::uuid, 'Austria'),  -- Sturm Graz W
    ('58b5668a-0818-590f-9239-7ca3d321014e'::uuid, 'Austria'),  -- Voitsberg
    ('003969c0-9c48-58d8-a316-bc4050f1b6b0'::uuid, 'Austria'),  -- WSPG Wels
    ('dd281da6-cece-572f-8023-f165f804faaf'::uuid, 'Austria'),  -- Wacker Innsbruck
    ('224eec69-563f-5271-9a55-9c1cae06ffdb'::uuid, 'Austria'),  -- Wolfsberger AC
    ('6286cb07-368d-589b-8247-14182eb5c5a4'::uuid, 'Azerbaijan'),  -- Turan
    ('9eeb240f-dc51-5aa5-ab40-5473b07b1352'::uuid, 'Belarus'),  -- Arsenal
    ('723f83b4-7361-53cc-aa05-0fb37602e52c'::uuid, 'Belarus'),  -- Bate Borisov
    ('c3d13578-cf9b-55d7-9ff9-f8083c37eb2f'::uuid, 'Belarus'),  -- Belshina
    ('340f0405-6057-5214-89ef-ddb888f1deda'::uuid, 'Belarus'),  -- Dinamo Brest
    ('ecf9b29a-cc20-57ba-8baa-2f5fcb7c67ec'::uuid, 'Belarus'),  -- FC Gomel
    ('5ee567c2-e314-586d-b809-691a5f3d5d10'::uuid, 'Belarus'),  -- FC Minsk
    ('6a12d158-75f8-51d3-8780-b4f9e7f2b35e'::uuid, 'Belarus'),  -- FC Vitebsk
    ('22268c23-7b79-5496-925e-9efb92b892c3'::uuid, 'Belarus'),  -- Neman
    ('8f6607ea-1f5f-558c-9887-a4120d7e11bb'::uuid, 'Belarus'),  -- Torpedo Zhodino
    ('79f7a4ea-c6d7-57f5-a9de-52e44d6df422'::uuid, 'Belgium'),  -- Anderlecht
    ('3a6445e1-e55e-5061-bb4f-7fe31d9dd956'::uuid, 'Belgium'),  -- Genk
    ('c9742885-589b-5533-9bcc-44068f299b82'::uuid, 'Belgium'),  -- KV Mechelen
    ('c74e7793-9e0c-5d0b-af56-f0c2eb529247'::uuid, 'Belgium'),  -- RAAL La Louvière
    ('e616e172-5930-5754-bf2a-ca526371ff43'::uuid, 'Belgium'),  -- Zulte Waregem
    ('c7c13c0e-f0d7-527b-96ea-f941df1b8081'::uuid, 'Bosnia and Herzegovina'),  -- Zrinjski
    ('a9ac8dc9-cf8b-52c1-ae33-2099b905f39f'::uuid, 'Bulgaria'),  -- Arda Kardzhali
    ('c32b02d3-0701-58df-90a5-641c386d5ad1'::uuid, 'Bulgaria'),  -- Botev Plovdiv
    ('c3e151fc-7b18-58d6-9f51-e726b1cf1cb3'::uuid, 'Bulgaria'),  -- Botev Vratsa
    ('1c1ef2f4-7fbe-58dc-9baa-c813d81bd24b'::uuid, 'Bulgaria'),  -- Cherno More Varna
    ('64ed8d9e-398a-58f8-820f-75823a11d826'::uuid, 'Bulgaria'),  -- Dunav Ruse
    ('5c209c05-004e-536e-ab74-e94d63bff76f'::uuid, 'Bulgaria'),  -- Lokomotiv Plovdiv
    ('ac7886d2-983f-57d4-a4ca-af4dcbecedac'::uuid, 'Bulgaria'),  -- Ludogorets
    ('6b71b978-6a6d-500b-9736-82b73b6de6f9'::uuid, 'Bulgaria'),  -- Ludogorets II
    ('4c58a1c2-d032-5d99-9316-38493f8acd4b'::uuid, 'Bulgaria'),  -- Septemvri Sofia
    ('98273148-ffd0-5281-bd1f-a666b10f3adb'::uuid, 'Bulgaria'),  -- Slavia Sofia
    ('a8ef1da4-ed9c-53cb-9ab1-f4dfbb917486'::uuid, 'Cambodia'),  -- Svay Rieng
    ('cd275499-ded8-5eb8-8cbe-80e74785c522'::uuid, 'Cameroon'),  -- Colombe
    ('99ae877c-ac60-5579-be97-99ec40fdd4bb'::uuid, 'Congo'),  -- Otôho d'Oyo
    ('b87c4f76-5e32-5b19-babd-588212737746'::uuid, 'Croatia'),  -- Bsk Bijelo Brdo
    ('a284e8f5-4c67-5703-84fa-7f655614efd4'::uuid, 'Croatia'),  -- HNK Gorica
    ('52af60d5-b91a-5116-8793-f21577cf48a2'::uuid, 'Croatia'),  -- Jadran LP
    ('7e814670-c70f-5fdf-b63b-b59934349932'::uuid, 'Croatia'),  -- NK Osijek
    ('bcc5b81f-396b-5b31-b302-fd845b3ca5cc'::uuid, 'Croatia'),  -- Orijent 1919
    ('29e98784-e92a-52ae-9988-70fb66d6c2f4'::uuid, 'Cyprus'),  -- AEK Larnaca
    ('d2e8499f-f8b0-525d-a3ed-d77c837583b2'::uuid, 'Cyprus'),  -- Apollon Limassol
    ('ca1789ff-d574-549a-b348-f1a902cc686a'::uuid, 'Cyprus'),  -- Aris
    ('72a65e51-db2e-5664-912c-a9744d8391e0'::uuid, 'Cyprus'),  -- Ermis
    ('a848762c-f1d7-5ea7-9c03-a60198b2a2bf'::uuid, 'Cyprus'),  -- Nea Salamis
    ('d2d14e13-7ca6-57dd-976b-2bd71172d31c'::uuid, 'Czech Republic'),  -- Artis
    ('2ab42cf7-e52b-5e92-adc0-5837838c8d80'::uuid, 'Czech Republic'),  -- Baník Ostrava
    ('90733dc3-432d-5628-92f9-d5ffbb39519d'::uuid, 'Czech Republic'),  -- Hradec Králové
    ('3a8796a8-3562-5b74-a2c1-02abc40d39d0'::uuid, 'Czech Republic'),  -- Karviná
    ('3bbc56c7-e610-5111-8c52-96de2eea4a7d'::uuid, 'Czech Republic'),  -- Kladno
    ('de92306b-0cff-5601-b632-34446d83d9b2'::uuid, 'Czech Republic'),  -- Mlada Boleslav
    ('424fd971-a3a5-5b93-80db-613fdf7e363a'::uuid, 'Czech Republic'),  -- Opava
    ('04febbd7-1b02-5977-9184-278f2ade7afb'::uuid, 'Czech Republic'),  -- Pardubice
    ('77c325d9-d093-5b48-8f11-9236a4fbbbeb'::uuid, 'Czech Republic'),  -- Prostějov
    ('ace5aa93-d812-504d-bac1-4db6a6a2f9c0'::uuid, 'Czech Republic'),  -- Příbram
    ('470096ec-9078-5910-a540-cb6e2e2665c0'::uuid, 'Czech Republic'),  -- Sigma Olomouc
    ('f768d2ad-998b-5cb4-8cc5-024eb154472c'::uuid, 'Czech Republic'),  -- Slovan Liberec
    ('f7c97929-4b56-5d4f-b39e-b8e7dea5b2c4'::uuid, 'Czech Republic'),  -- Slovan Liberec W
    ('670e869b-c7d9-5ae6-b2aa-64304b759b11'::uuid, 'Czech Republic'),  -- Sparta Praha
    ('f320b1c5-a18f-5d35-acb2-401a5627ac20'::uuid, 'Czech Republic'),  -- Sparta Praha W
    ('8d424b14-5649-52b7-ae3c-e79f66d0105d'::uuid, 'Czech Republic'),  -- Teplice
    ('f2413f20-f77d-54c3-a8d9-35570d1b5f35'::uuid, 'Czech Republic'),  -- Táborsko
    ('4e8c0f8f-d8e8-565c-9d60-fa5c55460d20'::uuid, 'Czech Republic'),  -- Třinec
    ('7bfef659-dd9b-5afb-943a-2dc7ae930fac'::uuid, 'Czech Republic'),  -- Viktoria Žižkov
    ('70d38640-d50e-5d1a-bb6b-9b85b57ce8cf'::uuid, 'Czech Republic'),  -- Vlašim
    ('bec29570-17a3-5b9e-86e2-6a94b797ba7e'::uuid, 'Czech Republic'),  -- Vysočina Jihlava
    ('6f0f13a9-537f-5c69-98bd-1014fb7e3c0b'::uuid, 'Czech Republic'),  -- Zbrojovka Brno
    ('e18b763e-2056-5622-aa52-0aab3021e05a'::uuid, 'Czech Republic'),  -- Zlin
    ('f4bd0b52-e364-54cb-9618-fd5bc66929a8'::uuid, 'Denmark'),  -- AC Horsens
    ('3b13d9be-367c-5563-bac8-b42eb44169ca'::uuid, 'Denmark'),  -- Aarhus
    ('f052a8c3-e281-50ab-8a79-4f3c262765a7'::uuid, 'Denmark'),  -- Brondby
    ('92ef7a19-aa93-5758-a223-94dc1d3b46e3'::uuid, 'Denmark'),  -- Brøndby W
    ('60b96975-a596-5000-a680-043c34e8392c'::uuid, 'Denmark'),  -- FC Copenhagen
    ('e4570cfc-dddf-5e49-9e57-a92b70cde66b'::uuid, 'Denmark'),  -- FC Nordsjaelland
    ('2c2bcda8-43ba-5f59-973b-f9e65f32dd97'::uuid, 'Denmark'),  -- Fortuna Hjørring W
    ('40d92ff0-f02f-5fa2-b5b8-22f392ae0233'::uuid, 'Denmark'),  -- Kolding IF
    ('35f55eb7-cc9e-5fd3-bae7-3341206aecba'::uuid, 'Denmark'),  -- Odense
    ('8803b2e2-3289-5391-a350-a898c7ed6710'::uuid, 'Denmark'),  -- Vejle
    ('e13d3e5a-f15b-5087-8d66-3d16c711506f'::uuid, 'Denmark'),  -- Vendsyssel FF
    ('1d07fbaa-445a-5685-a555-ca4be798e423'::uuid, 'Denmark'),  -- Viborg
    ('85cd0d85-8fc5-52fd-b048-ec2e562ab02c'::uuid, 'England'),  -- Arsenal W
    ('9648865b-e6be-56cf-9c84-fefa3cb3f978'::uuid, 'England'),  -- Aston Villa
    ('340f11d0-75dc-5422-820d-21c8a2d10604'::uuid, 'England'),  -- Bristol City
    ('1179b5db-2e2f-5b0b-9b16-41c00c8af620'::uuid, 'England'),  -- Chelsea W
    ('edd9a29a-13b2-5a98-835c-ae7510fdd86d'::uuid, 'England'),  -- Crystal Palace
    ('85ca16ef-6163-53de-a7c8-9b3519cd8dc4'::uuid, 'England'),  -- Crystal Palace U21
    ('771e21c8-7ff5-59dd-bc65-7d981161ec73'::uuid, 'England'),  -- Leicester City U21
    ('86c10c81-3dfc-5f6e-b39c-e84c65896f0e'::uuid, 'England'),  -- Manchester United U21
    ('e6b026ec-7131-570f-bcd8-094184de35f7'::uuid, 'England'),  -- Middlesbrough U21
    ('b210e32c-d662-5fdb-8ae6-2d228aed14de'::uuid, 'England'),  -- Nottingham Forest U21
    ('80ffc7c6-a09b-5730-b1ed-bad7b2135d48'::uuid, 'Estonia'),  -- Flora III
    ('afac8c14-5ddb-54e1-8630-adf96d4fe99e'::uuid, 'Finland'),  -- HJK W
    ('0ad2893e-de34-5fc3-b0bf-846cc5635c50'::uuid, 'France'),  -- Annecy
    ('3b8b50dd-6d2a-5a87-83a6-0513b38be178'::uuid, 'France'),  -- Boulogne
    ('017a5a43-6d1f-502b-9a7d-271faffc6bbd'::uuid, 'France'),  -- Clermont Foot
    ('bbe19fbf-89a6-5c20-9bf6-60ef4f66b3c5'::uuid, 'France'),  -- Dijon
    ('09d2764f-8b94-5561-8ba4-0b12ae1758f1'::uuid, 'France'),  -- Dunkerque
    ('a42f46dd-6fb9-5b22-832f-72450402f3f0'::uuid, 'France'),  -- Estac Troyes
    ('1dc6be0e-f04c-5827-bcab-8b7cfc95fba1'::uuid, 'France'),  -- Grenoble
    ('702eba5e-4699-557b-be69-d3b4ae97241b'::uuid, 'France'),  -- Guingamp
    ('79a29e9c-a2e2-5136-b48e-efa2fde7ec29'::uuid, 'France'),  -- Laval
    ('681cfc0a-60ea-51f4-b60a-a1fcc328156d'::uuid, 'France'),  -- Le Mans
    ('cca9e74f-b65a-5a1a-ae4c-8b91220d4cd5'::uuid, 'France'),  -- Lille
    ('e717bf95-e56f-5871-a32d-b5b6a2632aa7'::uuid, 'France'),  -- Lyon W
    ('4efdae95-196d-5aed-ab1c-df7acda357f8'::uuid, 'France'),  -- Nancy
    ('b58756cf-2b63-564f-9ab9-64d2f7f4005e'::uuid, 'France'),  -- PAU
    ('01dd0071-9dff-51a9-9ee8-ea0be898c49e'::uuid, 'France'),  -- Paris FC W
    ('155ea518-2454-50f7-be88-7743093d57eb'::uuid, 'France'),  -- Reims
    ('acd1c9ad-48fb-5c7c-9a75-d46c83a2e59e'::uuid, 'France'),  -- Rennes
    ('aa72103e-8034-57ec-9e2e-1def1104d469'::uuid, 'France'),  -- Rodez
    ('398c6df2-6f2c-55e7-8f64-de451dcdb3f6'::uuid, 'France'),  -- Saint Etienne
    ('97ca4207-9f22-5702-b116-81fdeade7703'::uuid, 'France'),  -- Sochaux
    ('7ed6a6b6-3cce-5d9e-ab8a-a5e59d44b0d3'::uuid, 'France'),  -- Stade Brestois 29
    ('7dbbcfba-5ce3-5d02-b52b-3cf801db60c9'::uuid, 'France'),  -- Toulouse
    ('bb0f447f-cd27-55e0-a91c-1cc296f96daf'::uuid, 'Georgia'),  -- Dinamo Batumi
    ('2759f9f2-2b96-5e5a-bf51-0d539644e653'::uuid, 'Germany'),  -- 1. FC Heidenheim
    ('60805a5e-7372-5f2a-b7e4-86ee2e9f0514'::uuid, 'Germany'),  -- 1. FC Kaiserslautern
    ('c30bcd0c-51b4-59c5-ba25-3f94c239bd0f'::uuid, 'Germany'),  -- 1. FC Köln
    ('04751eb7-48e2-58f3-b4dd-21f228e994ea'::uuid, 'Germany'),  -- 1. FC Nürnberg
    ('1f5748a1-ed82-5275-ae85-7128cdfcfc9b'::uuid, 'Germany'),  -- Arminia Bielefeld
    ('c8d6c294-ca79-5a05-9fa5-c3d64232e3d1'::uuid, 'Germany'),  -- Bayern Munich W
    ('d42f9339-dc6c-5e4a-8d83-b66ab33e2e1e'::uuid, 'Germany'),  -- Borussia Dortmund U19
    ('19b59125-f3b1-5888-933f-fe16b8550c2c'::uuid, 'Germany'),  -- Borussia Mönchengladbach
    ('e07ff2e5-4070-50be-898d-13a1badcc022'::uuid, 'Germany'),  -- Dynamo Dresden
    ('59d9421f-02f4-5215-ae35-49dd7cdfb0a2'::uuid, 'Germany'),  -- Eintracht Braunschweig
    ('2e0e2657-2018-5a94-a4e6-82061acde23f'::uuid, 'Germany'),  -- Eintracht Frankfurt W
    ('e7b54ace-46d5-5a98-a401-820db8ef182c'::uuid, 'Germany'),  -- Energie Cottbus
    ('8db6f1a1-5a79-52ee-828e-4382363c6cee'::uuid, 'Germany'),  -- FC Augsburg
    ('d2946b5e-b004-5ed8-8a22-8ea295291cd1'::uuid, 'Germany'),  -- FC Ingolstadt 04
    ('603e0970-4827-55d1-a25c-6fa389dd89ab'::uuid, 'Germany'),  -- FC Saarbrücken
    ('b2459509-e7b6-5fd4-8cb5-b62939ab92e0'::uuid, 'Germany'),  -- FC Schalke 04
    ('11c6ccaf-521b-54e9-b122-fa617fe91bc4'::uuid, 'Germany'),  -- FC St. Pauli
    ('7f8b5e30-c2fd-5872-b59e-ada36c3ae794'::uuid, 'Germany'),  -- FC Viktoria Köln
    ('125d0608-fd8c-576d-80bc-db91ad82a793'::uuid, 'Germany'),  -- FSV Mainz 05
    ('198ed53b-b8c8-5701-92a2-a9c734927875'::uuid, 'Germany'),  -- Hamburger SV
    ('9265ea5b-c103-5f4d-acad-06d9c31a8b64'::uuid, 'Germany'),  -- Hannover 96
    ('d5a9f019-1da0-51e0-ae34-714d61239d58'::uuid, 'Germany'),  -- Hertha BSC
    ('036e1c57-8623-57fe-9d8e-fc98fadd2cf0'::uuid, 'Germany'),  -- Holstein Kiel
    ('1c0e1f51-3584-552a-99a1-1d7745667803'::uuid, 'Germany'),  -- Karlsruher SC
    ('7cdf8b3c-0fd7-5a97-bba8-6c3f0730493a'::uuid, 'Germany'),  -- Luckenwalde
    ('1f97ce3a-2505-5fe9-8d11-a1e2a83ab41d'::uuid, 'Germany'),  -- Magdeburg II
    ('60d70bb4-b28e-5c5f-9f31-12c208205476'::uuid, 'Germany'),  -- Rot Weiss Ahlen
    ('8828c923-da4f-5d5d-a21e-3c7028bd9e75'::uuid, 'Germany'),  -- Rot-Weiß Essen
    ('946ddd2c-9f67-5ef8-98ba-376a9325a58c'::uuid, 'Germany'),  -- SC Freiburg
    ('70cc0850-0b40-5732-aa37-0da9538abe5c'::uuid, 'Germany'),  -- SC Paderborn 07
    ('df358bbc-32a1-54d4-ab8c-95355281a582'::uuid, 'Germany'),  -- SG Sonnenhof Grossaspach
    ('d2628f38-32d6-5e22-9ece-96a8e233e20d'::uuid, 'Germany'),  -- SV Darmstadt 98
    ('8d72f632-a468-5579-bf3a-6ddc20cfcc44'::uuid, 'Germany'),  -- SV Wehen
    ('e69a715e-f2d7-5ae4-9092-3cdf02abdfbe'::uuid, 'Germany'),  -- Stuttgart U19
    ('0b83de08-d746-50ef-a745-ac487d3eccf3'::uuid, 'Germany'),  -- Verl
    ('3c7794ab-72bd-5b2a-897c-9460699b2d25'::uuid, 'Germany'),  -- VfL Bochum
    ('b307c089-4198-56f7-b0bf-fcab72abeb9d'::uuid, 'Germany'),  -- VfL Wolfsburg W
    ('d0e94845-265e-5c19-b57a-7af2e70c1428'::uuid, 'Germany'),  -- Waldhof Mannheim
    ('72ce96a4-fe17-538f-a6cf-dd4e449180f0'::uuid, 'Germany'),  -- Würzburger Kickers
    ('7a2fdcdc-2877-5704-aad4-28c86f8e3710'::uuid, 'Gibraltar'),  -- Magpies
    ('f5c12735-3c31-5773-b22d-b226e6755d0d'::uuid, 'Greece'),  -- PAOK
    ('0165e34f-62cd-56e0-afa6-fed9f3e751ac'::uuid, 'Hungary'),  -- Ajka
    ('8c794602-dd50-57fb-9d38-ebc8c08f716b'::uuid, 'Hungary'),  -- Debreceni VSC
    ('1c10cf04-30e5-5a82-a8f9-aec0c64ce6e2'::uuid, 'Hungary'),  -- Fehérvár FC
    ('3a1e68b9-2f68-553d-890c-c6405c5a39f6'::uuid, 'Hungary'),  -- Nyiregyhaza
    ('731d8a75-ad0c-5b1d-b765-7426eda806eb'::uuid, 'Hungary'),  -- Ujpest
    ('83777aaa-757c-502b-9e96-6c4efbca7d6c'::uuid, 'India'),  -- Dempo
    ('1173294a-e505-5f6c-bdb2-5f128b11dd53'::uuid, 'India'),  -- East Bengal
    ('8dd6e99f-02e9-5b72-87db-a57841206075'::uuid, 'India'),  -- Goa
    ('c0f025fa-15a9-5a47-8141-84004c9ab2ef'::uuid, 'Indonesia'),  -- Persib Bandung
    ('1f8adf0c-8ebd-5674-bf3e-351ac2f72011'::uuid, 'Indonesia'),  -- Pusamania Borneo
    ('1be04fb1-b72b-5f9d-9f9e-9d2532e6e909'::uuid, 'Israel'),  -- Maccabi Haifa
    ('e21bfb27-ed53-5b16-937c-ae1412ef756e'::uuid, 'Italy'),  -- Benevento
    ('73e3993c-4096-5dbf-bf36-c404b22d493f'::uuid, 'Italy'),  -- Como U19
    ('f7248295-315e-53eb-870d-a00f5cce7131'::uuid, 'Italy'),  -- Frosinone
    ('c5b0d6fc-bf8b-58de-8d88-905751a93e5b'::uuid, 'Italy'),  -- Genoa
    ('785590d9-4cec-5f63-a48e-60a8d005da77'::uuid, 'Italy'),  -- Hellas Verona
    ('9d41f494-54ee-5b87-9521-2666c92a703c'::uuid, 'Italy'),  -- Inter
    ('3f3ce60c-f1bc-5bcc-8cff-6939dbbf78b2'::uuid, 'Italy'),  -- Juve Stabia
    ('4e238386-b735-56c4-84d3-59040a6c288c'::uuid, 'Italy'),  -- Juventus
    ('28d787fa-f497-5544-bd93-405eeeb774a6'::uuid, 'Italy'),  -- Juventus W
    ('c28ccdbc-ab36-5f9c-942d-dc35279a3e9d'::uuid, 'Italy'),  -- Lazio
    ('e2ea6d35-f97e-50d0-bca4-927e239cf344'::uuid, 'Italy'),  -- Lumezzane
    ('d9a10c55-15f7-5e2c-8976-760098928385'::uuid, 'Italy'),  -- Monza
    ('7938ae5e-f50e-5506-a850-84765529a52e'::uuid, 'Italy'),  -- Roma W
    ('b9fb0f04-7383-508d-92eb-f62cc1853f7c'::uuid, 'Italy'),  -- Sudtirol
    ('3cccb019-da27-56b1-b902-4a7958b9d669'::uuid, 'Italy'),  -- Vicenza Virtus
    ('ec10f90a-5275-5a37-ad8c-83883b66b68f'::uuid, 'Kosovo'),  -- Drenica Skënderaj
    ('2d5c160d-543b-5a84-ab39-783b89b50f9d'::uuid, 'Kosovo'),  -- Llapi
    ('6d80f2a7-2ffb-50c7-8c5d-bb1b74dd1fdc'::uuid, 'Laos'),  -- Young Elephant
    ('5c66fb9c-1b6e-5c6f-b9e0-cdf0f69e4421'::uuid, 'Latvia'),  -- Auda
    ('01373cfc-9501-5629-bf95-7a1f2cc979ff'::uuid, 'Latvia'),  -- FK Liepaja
    ('0a5d1bd8-2a70-51ff-b692-69630a364853'::uuid, 'Latvia'),  -- Riga
    ('eb563574-bc6a-57ee-98b9-7c8b8ff4b40d'::uuid, 'Libya'),  -- Al Ahli Tripoli
    ('4b5bb689-3627-533e-9d54-3fd484bb5a02'::uuid, 'Libya'),  -- Al Hilal
    ('53abc690-f2a0-5483-a576-6463ac51695d'::uuid, 'Libya'),  -- Asswehly
    ('ca850731-4d10-568a-b804-326b56cc845d'::uuid, 'Lithuania'),  -- FK Zalgiris Vilnius
    ('ead445b5-fbc0-5d84-be22-92968b281527'::uuid, 'Lithuania'),  -- Panevėžys
    ('1e1dd073-6a0d-57f9-8e18-4bedb8b4deca'::uuid, 'Malaysia'),  -- Johor Darul Takzim FC
    ('bdb4c254-ea7e-5942-ae3a-4734347947b1'::uuid, 'Malaysia'),  -- Kuching FA
    ('b1c9dbd4-7e2a-5ad1-80f3-e39e74759a15'::uuid, 'Malaysia'),  -- Terengganu
    ('e02c0180-7318-5c61-a103-94e1e42e4b79'::uuid, 'Mali'),  -- Diarra
    ('3c91a462-9ae3-5797-bd49-62cc55d4f113'::uuid, 'Mali'),  -- Réal Bamako
    ('68b5252e-b7fd-545d-9b38-2bfc172ab2f1'::uuid, 'Mexico'),  -- Club America
    ('e61485d4-ea4e-5c1a-af54-46de4d0549a8'::uuid, 'Mexico'),  -- Guadalajara Chivas
    ('59733008-9933-5c5d-ac18-798d30a839be'::uuid, 'Mexico'),  -- Monterrey
    ('bdd9a05a-8c97-59e3-8442-6422d5022239'::uuid, 'Mexico'),  -- Toluca
    ('f3638a76-45bc-57f3-8039-bd32f88baa19'::uuid, 'Montenegro'),  -- Mladost DG
    ('1be45353-4f9a-5ee8-8f11-22813777ac34'::uuid, 'Montenegro'),  -- Mornar
    ('b94c661b-a3e1-58bb-8bca-c645400d6d85'::uuid, 'Netherlands'),  -- AZ U19
    ('3ecee774-e81c-5a6a-aaef-158ba359d16e'::uuid, 'Netherlands'),  -- Ajax W
    ('925cdb2b-62b1-5d04-9c99-74085fb29edd'::uuid, 'Netherlands'),  -- Feyenoord U19
    ('d88b9e06-7e88-5dcf-aeda-fcf3e3a18e52'::uuid, 'Netherlands'),  -- Feyenoord W
    ('333344c9-773e-5658-a90a-dfeaff867aea'::uuid, 'Netherlands'),  -- PSV U19
    ('fc9c76b6-224c-5bbe-8bda-630605fd0396'::uuid, 'Netherlands'),  -- PSV/Eindhoven W
    ('3d035df3-6298-5e17-822a-f8ad9f5267f0'::uuid, 'North Macedonia'),  -- FK Rabotnicki
    ('ad10acd1-149c-5af5-b184-68e8c676dad3'::uuid, 'North Macedonia'),  -- Shkendija
    ('0335e4c9-fb9e-5b2a-b32e-de012fc2452d'::uuid, 'North Macedonia'),  -- Tikveš
    ('2cb75aac-db94-56cf-84e5-9d75d7525cc5'::uuid, 'Norway'),  -- Bodø / Glimt U19
    ('65359277-bb94-5062-9cd6-20a5ef7f44d4'::uuid, 'Norway'),  -- Brann
    ('9fe516e7-22b0-5949-9d1d-e02fdefaa515'::uuid, 'Norway'),  -- Brann W
    ('cea8e365-fcb3-5ae6-8326-bba8d39ee451'::uuid, 'Norway'),  -- Fredrikstad
    ('7e1d2300-e20f-52c1-81cb-26f73826a47a'::uuid, 'Norway'),  -- Kristiansund BK
    ('3e28b767-77c4-5012-9918-69a7b2c788f0'::uuid, 'Norway'),  -- Molde
    ('64854b6f-39bb-5900-afdb-8b544b2c3455'::uuid, 'Norway'),  -- Rosenborg
    ('7f43e3ed-8b5c-5235-985e-f044cbb497ab'::uuid, 'Norway'),  -- Rosenborg W
    ('a4cadf50-7630-55f6-8c01-216c39354b8f'::uuid, 'Norway'),  -- Stabæk U19
    ('f64cb150-ae09-5691-857a-edaf7aaeccc5'::uuid, 'Norway'),  -- Start
    ('10a82470-09d4-5e28-abcc-21a512e1230c'::uuid, 'Norway'),  -- Strømsgodset U19
    ('810619f4-5986-52fa-bb5d-86cc8bb89973'::uuid, 'Norway'),  -- Viking U19
    ('1e566fec-cf9b-5730-acb9-1db22d8ab72e'::uuid, 'Norway'),  -- Vålerenga W
    ('6a7ea3da-abdd-5f51-84ef-7347f056c942'::uuid, 'Oman'),  -- Al Seeb
    ('4b1e92bf-4782-54f7-acb3-11043291b7f8'::uuid, 'Peru'),  -- Alianza Lima W
    ('ccdbd5b4-0e2e-55bb-a212-16048a9e003e'::uuid, 'Peru'),  -- U. de Deportes W
    ('42c9f27e-83e3-5f10-a18d-8cc5778e633b'::uuid, 'Philippines'),  -- Taguig
    ('4b99750d-18b3-55dd-aefa-980a6f0337b1'::uuid, 'Poland'),  -- Arka Gdynia
    ('0bb8b99b-3e29-5399-94d2-810ecf0b95e3'::uuid, 'Poland'),  -- Chrobry Głogów
    ('39c8b28c-9d05-5f4d-96f9-d84dfe315bbb'::uuid, 'Poland'),  -- Cracovia Krakow
    ('a66ca71a-1011-5433-9283-a470c4705dc1'::uuid, 'Poland'),  -- Czarni Sosnowiec W
    ('367c0fb0-68e0-5c47-9c68-e6772dd3dc01'::uuid, 'Poland'),  -- GKS Katowice
    ('60c8894c-aa8d-5da7-a6fc-536b3e8c9ed5'::uuid, 'Poland'),  -- Gornik Zabrze
    ('d4c3919f-ad49-53d7-9e28-7a77db02d49e'::uuid, 'Poland'),  -- Jagiellonia
    ('efb4a560-568a-5f18-838c-3868749d8f75'::uuid, 'Poland'),  -- Korona Kielce
    ('edcae782-22c2-5bcf-bec3-78b4b3ccafc1'::uuid, 'Poland'),  -- Lech Poznan
    ('4672b5bb-ce1a-5609-b6da-5b2907b2849a'::uuid, 'Poland'),  -- Lechia Gdansk
    ('a5702419-d5d5-55c1-a37e-4e31419fae4d'::uuid, 'Poland'),  -- Legia Warszawa
    ('2c1cdb26-09c5-5134-8efd-eb5e21dccb0b'::uuid, 'Poland'),  -- Miedz Legnica
    ('9298585d-df36-5164-975a-6337b978dc28'::uuid, 'Poland'),  -- Nieciecza
    ('dccbdcf0-8ba1-53e6-8c23-b5429914ce1f'::uuid, 'Poland'),  -- Odra Opole
    ('fe8c5fae-eee2-561f-bfe0-0cf376730255'::uuid, 'Poland'),  -- Piast Gliwice
    ('99e141ca-d960-5d72-8e82-c7ec29df010e'::uuid, 'Poland'),  -- Podbeskidzie
    ('52dbf608-fd2f-5ed7-974f-ac44f90284f7'::uuid, 'Poland'),  -- Pogoń Grod. Mazowiecki
    ('3a7a3d60-5937-5a7f-a90f-4d077c47851f'::uuid, 'Poland'),  -- Polonia Bytom
    ('d3439e74-2963-50a3-af7c-a629ed34dc86'::uuid, 'Poland'),  -- Polonia Warszawa
    ('3b0fdbf9-2f3c-5c26-9267-b2598303f7a4'::uuid, 'Poland'),  -- Puszcza Niepołomice
    ('892f57e2-779a-51fc-9822-53004e65d2c4'::uuid, 'Poland'),  -- Radomiak Radom
    ('bed30904-4e17-5c3b-94d7-5f1d0faf6c80'::uuid, 'Poland'),  -- Raków Częstochowa
    ('79d1a9ec-cc13-591d-94b0-06cd8f7aff4f'::uuid, 'Poland'),  -- Ruch Chorzów
    ('5c3a9bef-4c3c-57f3-ab3a-8dfcd6209c19'::uuid, 'Poland'),  -- Slask Wroclaw
    ('f195ae48-3e4a-507d-997d-466ca4258f64'::uuid, 'Poland'),  -- Stal Rzeszów
    ('74e5aa83-00c0-5dcf-9520-0582f6757d72'::uuid, 'Poland'),  -- Unia Skierniewice
    ('6757cb74-be3e-5326-b04d-2a2ec41e57cf'::uuid, 'Poland'),  -- Warta Poznań
    ('466c3e2e-b8ed-5355-9395-c493a7f9f3a6'::uuid, 'Poland'),  -- Wieczysta Kraków
    ('222f78b6-8858-5ecf-b0a8-dda3013f1808'::uuid, 'Poland'),  -- Wisla Krakow
    ('2c8b67ae-8403-5fc1-8e67-cca34d8ba10e'::uuid, 'Poland'),  -- Wisla Plock
    ('62f58608-c210-5337-a114-013a1739b25a'::uuid, 'Poland'),  -- Zaglebie Lubin
    ('92e1ccbc-2401-545f-b871-0027090169b4'::uuid, 'Poland'),  -- ŁKS Łódź
    ('61a3a4b3-df5d-541a-bbc1-d4c041be431f'::uuid, 'Portugal'),  -- FC Porto
    ('13f22959-5f51-5746-924d-a91ad10f0a8e'::uuid, 'Portugal'),  -- SL Benfica W
    ('b35dc379-97de-5452-b3e0-c944ed8cb581'::uuid, 'Portugal'),  -- Sporting CP B
    ('217a12d8-4b71-5f49-b6f7-ed9b0c8da0df'::uuid, 'Portugal'),  -- Sporting CP W
    ('8093f1c8-75a4-514b-b205-42bd89c0e035'::uuid, 'Portugal'),  -- Torreense W
    ('df95cc4c-af84-556d-956a-28433fd77462'::uuid, 'Romania'),  -- Arges Pitesti
    ('ee5f4068-75ea-56b8-9944-650790aab1bf'::uuid, 'Romania'),  -- CS Afumati
    ('527e2d0d-30e9-55ff-9134-d073148ff6d0'::uuid, 'Romania'),  -- Cetate Deva
    ('54f52b1a-4e0f-51ad-9a62-837d9042639a'::uuid, 'Romania'),  -- Chindia Targoviste
    ('c6da1f14-b300-5161-9c14-827ad82f185d'::uuid, 'Romania'),  -- Corvinul Hunedoara
    ('c5b6bf47-9c10-5794-84e6-2509bd043a9b'::uuid, 'Romania'),  -- FC Bacau
    ('201be98a-f442-5824-bf55-d101a9c0560a'::uuid, 'Romania'),  -- Farul Constanţa W
    ('ce882c1d-fc25-5e08-84cc-82d8bb9e44b8'::uuid, 'Romania'),  -- Oţelul
    ('635d3200-d42a-531e-bc98-e608afcfd50d'::uuid, 'Romania'),  -- Petrolul Ploiesti
    ('b6217c38-a33a-56a8-a404-9693e107fe81'::uuid, 'Romania'),  -- Rapid
    ('5121ddec-f41c-578c-bc44-a319116c8102'::uuid, 'Romania'),  -- Slatina
    ('c7b0c99f-6b25-57b7-b5ff-e06fae7685e9'::uuid, 'Romania'),  -- Viitorul Şelimbăr
    ('e164042c-9600-56e6-844a-1cd7067d067a'::uuid, 'Russia'),  -- Arsenal Tula
    ('6e035679-bbfa-5095-ae2c-54150de20b72'::uuid, 'Russia'),  -- CSKA Moscow
    ('8fb71411-dc50-5b66-9fc4-d9808c42984f'::uuid, 'Russia'),  -- Dynamo
    ('a4d0f78d-aa67-5d53-86a5-e972d0e4c9b4'::uuid, 'Russia'),  -- FC Orenburg
    ('1ac7d3a2-e61a-5603-8861-bec15d3361cd'::uuid, 'Russia'),  -- Fakel
    ('039aa215-b8b2-5fbe-a1f2-cbd2a95a0755'::uuid, 'Russia'),  -- Lokomotiv
    ('6549f0a5-90df-5f5c-804b-f42697dd8f1c'::uuid, 'Russia'),  -- Rodina Moskva
    ('cea43fb9-01a1-56ea-b5f8-d4e1fc5b8a73'::uuid, 'Russia'),  -- Tekstilshchik
    ('f25fa7e6-d7b2-563e-b5af-894504c05351'::uuid, 'Russia'),  -- Torpedo Moskva
    ('a14de05b-e4b7-558d-be49-4a4e58888caa'::uuid, 'Russia'),  -- Zenit
    ('3ca3609e-21db-5e9f-84b2-fe823c2608f9'::uuid, 'Scotland'),  -- Aberdeen
    ('7f74a857-e734-505d-b66c-333e341fbf8f'::uuid, 'Scotland'),  -- Dunfermline
    ('c5159f3e-aa5c-5aa2-8715-42520178fcbc'::uuid, 'Singapore'),  -- Home United
    ('7e213322-1611-5e19-9fd2-d6c44f44280c'::uuid, 'Singapore'),  -- Tampines Rovers
    ('6fa36c8e-141f-5e52-a192-266a7b4b9e92'::uuid, 'Slovakia'),  -- AS Trencin
    ('e720cbe8-301a-5c02-8019-8e4b6d7a618f'::uuid, 'Slovakia'),  -- FK Košice
    ('3f542f49-51c2-5b1b-a248-7ac6d29a81f9'::uuid, 'Slovakia'),  -- Komárno
    ('ede9a0ef-b506-5ca8-bce6-5c1cb6311b7e'::uuid, 'Slovakia'),  -- Ružomberok
    ('a7ba1f1c-ea74-5586-afad-c7b9c1012151'::uuid, 'Slovakia'),  -- Skalica
    ('231a0908-d5c6-5c3b-92e5-42e484fb4216'::uuid, 'Slovakia'),  -- Spartak Myjava W
    ('ada809bd-6ffc-54c9-b75b-9165ecc9c133'::uuid, 'Slovakia'),  -- Zemplín Michalovce
    ('ce0a0fd2-9b97-5d95-81d7-a87d3834335a'::uuid, 'Slovakia'),  -- Žilina
    ('8a4bef52-93a0-5a68-8fb6-3644b629d294'::uuid, 'Slovenia'),  -- Bravo
    ('13870b65-14f6-532e-a2bb-f7d7687bd329'::uuid, 'Slovenia'),  -- Koper
    ('3c597fcb-cdcb-5a4a-9aed-27ed77a0bfbd'::uuid, 'Spain'),  -- Barcelona W
    ('af4e7189-2a4b-5a1d-824f-32ec382623e1'::uuid, 'Spain'),  -- Deportivo La Coruna
    ('7adf5562-7bb3-5d91-8cb3-7d4ca15c2a2b'::uuid, 'Spain'),  -- Real Sociedad II
    ('eebc18bc-9c88-5be3-9aea-2e49c29ef3b0'::uuid, 'Spain'),  -- Real Sociedad W
    ('c582622a-9cc7-5249-a79b-7012bf10f35b'::uuid, 'Spain'),  -- Sevilla
    ('1a5dbd80-6d33-5cd2-8396-ed788a5a9486'::uuid, 'Sweden'),  -- BK Hacken
    ('882918dc-df84-513e-9e1c-b2e9883d626c'::uuid, 'Sweden'),  -- Degerfors IF
    ('179b095d-6c8f-5d2a-a343-26a207a3d129'::uuid, 'Sweden'),  -- Djurgardens IF
    ('95a94154-143d-53d5-9d7d-b893c52bb454'::uuid, 'Sweden'),  -- GIF Sundsvall
    ('237c5ba3-4c8b-59f3-9a77-554932d71b3b'::uuid, 'Sweden'),  -- Halmstad
    ('c8df3dfe-3471-5f8f-88c1-5498b1fc7bda'::uuid, 'Sweden'),  -- Hammarby FF
    ('d160817b-1f9a-55de-9b71-09489d991a47'::uuid, 'Sweden'),  -- Hammarby W
    ('ab4dd819-5a58-5032-a5af-23c2100f4fc4'::uuid, 'Sweden'),  -- Häcken W
    ('6cd10c6a-369a-56d3-998a-4b09ef6d8489'::uuid, 'Sweden'),  -- IF Elfsborg
    ('2a2357d2-6c6f-5d96-9b8a-ffc99c4c287d'::uuid, 'Sweden'),  -- IFK Goteborg
    ('b71d0842-a73d-5424-bc09-180383218b93'::uuid, 'Sweden'),  -- IFK Norrkoping
    ('9ff303c4-9054-5dd7-a3b1-8e81bf7c71e1'::uuid, 'Sweden'),  -- IK brage
    ('8b5d9e0a-62f2-5c9e-903b-3a2c6d7559fe'::uuid, 'Sweden'),  -- Kalmar FF
    ('030aaf0e-3798-5774-8b9c-62f97a331b35'::uuid, 'Sweden'),  -- Malmo FF
    ('e6a306f8-7259-563c-b848-8da75aa04104'::uuid, 'Sweden'),  -- Malmö FF W
    ('e5ac699f-3990-5c3b-b056-112505c576a2'::uuid, 'Sweden'),  -- Orebro SK
    ('ea446aed-da18-56ab-9de4-13e31b2751e9'::uuid, 'Sweden'),  -- Osters IF
    ('40c22465-3ada-57f0-9b08-6ed629bf0ce5'::uuid, 'Sweden'),  -- Ostersunds FK
    ('44abd5f7-8ad6-58d4-805d-6c4bcc2a9b14'::uuid, 'Sweden'),  -- Sandviken
    ('07b1f35a-9fbf-51ff-b2c6-069bd608a0a9'::uuid, 'Sweden'),  -- Sirius
    ('edc197b5-d09d-58a0-ab33-70f32a304982'::uuid, 'Sweden'),  -- United Nordic
    ('fab0dbf1-8130-5382-8f6a-346287470ef7'::uuid, 'Sweden'),  -- Varbergs BoIS FC
    ('abdaa20d-4df9-5dac-81d9-357007232fb4'::uuid, 'Sweden'),  -- Vasteras SK FK
    ('970ce93c-0793-596b-8305-b8abe6ed47c6'::uuid, 'Switzerland'),  -- BSC Young Boys
    ('7dc92bb7-394a-5ba8-b518-ac0d5e15122b'::uuid, 'Switzerland'),  -- FC Aarau
    ('4e282294-066a-50d4-bff4-4f881e2a0b1e'::uuid, 'Switzerland'),  -- FC Basel 1893
    ('8acaa7f9-03da-5564-b9d0-7f77dfafb27a'::uuid, 'Switzerland'),  -- FC Lugano
    ('440b6f89-e8c1-5687-a043-79e2e9e3898b'::uuid, 'Switzerland'),  -- FC Luzern
    ('8bef9555-00a3-54ce-a045-0805dacbbab2'::uuid, 'Switzerland'),  -- FC ST. Gallen
    ('e27a36fc-a61e-578a-af36-d8a9d2cc9cc1'::uuid, 'Switzerland'),  -- FC Sion
    ('42be4516-99c6-5fa9-864d-331b4902dc28'::uuid, 'Switzerland'),  -- FC Thun
    ('15a67e57-2775-5fa2-b1b7-5959c9cb958e'::uuid, 'Switzerland'),  -- FC Winterthur
    ('449a7a7c-0494-5a89-a824-91303c97db58'::uuid, 'Switzerland'),  -- Grasshoppers
    ('8180279d-6687-54d4-93ae-5a7848b264ff'::uuid, 'Switzerland'),  -- Neuchatel Xamax FC
    ('bda98309-54aa-5cb2-bffa-f1f2dbd66f79'::uuid, 'Switzerland'),  -- SC Kriens
    ('9dcc02a8-4d8e-5f0c-b5b3-1f4238b1f880'::uuid, 'Switzerland'),  -- Servette FC
    ('d5fd00b8-c9b5-5daa-9470-d5fcaa773a01'::uuid, 'Switzerland'),  -- Stade Lausanne-Ouchy
    ('f75d3c49-5258-582a-8291-dc0a965abeba'::uuid, 'Switzerland'),  -- Yverdon Sport
    ('ec292960-89bd-5db7-8766-5a7ad4a9b02c'::uuid, 'Thailand'),  -- Buriram United
    ('7d01d68d-7eb6-5521-994b-d1e94d32ded4'::uuid, 'Thailand'),  -- Port FC
    ('579aef40-efec-508c-b5fe-7e34073f5b01'::uuid, 'Thailand'),  -- Ratchaburi
    ('e84a2b19-70c9-5aa8-8375-1aa0b8c2ef18'::uuid, 'Trinidad and Tobago'),  -- Athletic Club
    ('3a78090a-e5ee-5fbf-a418-065f7440468e'::uuid, 'Trinidad and Tobago'),  -- Club Sando
    ('9da6c531-e068-5770-a69c-7a0318146114'::uuid, 'Trinidad and Tobago'),  -- Police
    ('79f453be-149e-59cb-b61e-0289addbb45e'::uuid, 'Turkey'),  -- Fenerbahçe
    ('fa588933-5f15-58b1-b2a9-2f32cf29d610'::uuid, 'Turkey'),  -- Galatasaray
    ('f6e212ec-b67d-52d7-ab67-3fdf68b29bcb'::uuid, 'Turkey'),  -- Konyaspor
    ('f04f6af2-44b7-55fb-9d52-73db31df36a6'::uuid, 'Turkey'),  -- Pendikspor
    ('2c24e1bc-3c4d-5bac-a5f6-5e22fec6461d'::uuid, 'Turkmenistan'),  -- Arkadag
    ('e63a0575-c080-5f53-b235-d8404429b53b'::uuid, 'USA'),  -- DC United
    ('8f6cf1c9-e994-5102-8cd4-8e97061c80f7'::uuid, 'USA'),  -- San Antonio
    ('a1f02645-a2bf-5ee7-939d-2c875b217bf0'::uuid, 'Ukraine'),  -- Bukovyna
    ('caa269fc-727e-5c30-84fa-838ca1fbe7f4'::uuid, 'Ukraine'),  -- Epitsentr Dunayivtsi
    ('396e7f07-35ba-523c-96cd-4d6e55281a02'::uuid, 'Ukraine'),  -- Karpaty
    ('3aff233e-94a1-53bb-9ffe-9d59a6a0fd6d'::uuid, 'Ukraine'),  -- Kryvbas KR
    ('2d68e1fe-026e-543b-9fcf-8e7763c3035c'::uuid, 'Ukraine'),  -- Shakhtar Donetsk
    ('3f466d40-6dde-57fa-ba98-c45af048bd8a'::uuid, 'Vietnam'),  -- Công An Nhân Dân
    ('6bee7e39-e847-54ae-a430-5e97269b65bf'::uuid, 'Vietnam')  -- Ho Chi Minh
) v(team_id, country)
WHERE t.team_id = v.team_id AND t.country = 'World';

-- +goose Down
UPDATE football.product_teams t
SET country = 'World', updated_at = statement_timestamp()
FROM (VALUES
    ('61bdfb40-12ae-5261-a597-8531529ae32c'::uuid, 'Albania'),
    ('2c88fda8-ace6-5214-a29f-1eb689d3f4cd'::uuid, 'Albania'),
    ('665f387e-d0e2-5f4c-b92f-d0b453fd8b62'::uuid, 'Albania'),
    ('72890e3a-8217-57e6-91ce-601534cfeee6'::uuid, 'Andorra'),
    ('2c5914dd-bc9f-5c6e-9372-27e99a27b7c1'::uuid, 'Andorra'),
    ('bded9ee7-f354-58c9-b986-85792734ae2c'::uuid, 'Armenia'),
    ('35185df7-f3bb-578a-8c5e-3d6528b19b19'::uuid, 'Armenia'),
    ('4d0e19b9-11ea-5c8a-bfea-bdd32ff72dc7'::uuid, 'Armenia'),
    ('b9e8c21f-338b-5697-9349-c7a4af7a981f'::uuid, 'Armenia'),
    ('b812bd72-755e-50fd-8356-28033d8760b7'::uuid, 'Australia'),
    ('1b2bc586-6b8f-51c2-b2cb-acd3e072441a'::uuid, 'Australia'),
    ('d56208ba-e947-5866-b132-45b8bead0aa2'::uuid, 'Australia'),
    ('d2570d99-0297-5793-aeb6-11cd7506b2af'::uuid, 'Australia'),
    ('d867b8b7-1c71-5529-a50d-0cbc342a4143'::uuid, 'Austria'),
    ('d2dcfdec-745a-59f8-801a-4bd58a9b8f63'::uuid, 'Austria'),
    ('ea7a791a-61a9-50c8-9f91-b2d9071bfebd'::uuid, 'Austria'),
    ('fc989da8-48d1-5e18-ab6f-5e39c484d6ee'::uuid, 'Austria'),
    ('ec7c05fb-a7e9-5ded-a337-988ba0662375'::uuid, 'Austria'),
    ('4bbeeb4b-567a-5f87-a39d-8d9ecb1934cb'::uuid, 'Austria'),
    ('eaf9d07e-50bd-58b6-9631-389641748261'::uuid, 'Austria'),
    ('ba4a2fca-9189-588d-8845-7ed2b4ed3bc6'::uuid, 'Austria'),
    ('a0442c2b-9321-520f-b4b3-336a14a49c92'::uuid, 'Austria'),
    ('95a6692b-0040-5f40-ab9c-861858849b4e'::uuid, 'Austria'),
    ('c087bd67-8e59-5096-841e-343c4a2463c5'::uuid, 'Austria'),
    ('161adf16-057d-5c08-99af-fc6c6193f45b'::uuid, 'Austria'),
    ('789ea9cb-87a7-5c24-a183-fdf26442b7c8'::uuid, 'Austria'),
    ('dcfe413e-d9c2-5dc7-8723-018e695a33fe'::uuid, 'Austria'),
    ('eb4357a5-41a6-5b92-81f7-90483fc3a935'::uuid, 'Austria'),
    ('e1f459b2-9eff-5065-a38a-e21d6b98b740'::uuid, 'Austria'),
    ('58b5668a-0818-590f-9239-7ca3d321014e'::uuid, 'Austria'),
    ('003969c0-9c48-58d8-a316-bc4050f1b6b0'::uuid, 'Austria'),
    ('dd281da6-cece-572f-8023-f165f804faaf'::uuid, 'Austria'),
    ('224eec69-563f-5271-9a55-9c1cae06ffdb'::uuid, 'Austria'),
    ('6286cb07-368d-589b-8247-14182eb5c5a4'::uuid, 'Azerbaijan'),
    ('9eeb240f-dc51-5aa5-ab40-5473b07b1352'::uuid, 'Belarus'),
    ('723f83b4-7361-53cc-aa05-0fb37602e52c'::uuid, 'Belarus'),
    ('c3d13578-cf9b-55d7-9ff9-f8083c37eb2f'::uuid, 'Belarus'),
    ('340f0405-6057-5214-89ef-ddb888f1deda'::uuid, 'Belarus'),
    ('ecf9b29a-cc20-57ba-8baa-2f5fcb7c67ec'::uuid, 'Belarus'),
    ('5ee567c2-e314-586d-b809-691a5f3d5d10'::uuid, 'Belarus'),
    ('6a12d158-75f8-51d3-8780-b4f9e7f2b35e'::uuid, 'Belarus'),
    ('22268c23-7b79-5496-925e-9efb92b892c3'::uuid, 'Belarus'),
    ('8f6607ea-1f5f-558c-9887-a4120d7e11bb'::uuid, 'Belarus'),
    ('79f7a4ea-c6d7-57f5-a9de-52e44d6df422'::uuid, 'Belgium'),
    ('3a6445e1-e55e-5061-bb4f-7fe31d9dd956'::uuid, 'Belgium'),
    ('c9742885-589b-5533-9bcc-44068f299b82'::uuid, 'Belgium'),
    ('c74e7793-9e0c-5d0b-af56-f0c2eb529247'::uuid, 'Belgium'),
    ('e616e172-5930-5754-bf2a-ca526371ff43'::uuid, 'Belgium'),
    ('c7c13c0e-f0d7-527b-96ea-f941df1b8081'::uuid, 'Bosnia and Herzegovina'),
    ('a9ac8dc9-cf8b-52c1-ae33-2099b905f39f'::uuid, 'Bulgaria'),
    ('c32b02d3-0701-58df-90a5-641c386d5ad1'::uuid, 'Bulgaria'),
    ('c3e151fc-7b18-58d6-9f51-e726b1cf1cb3'::uuid, 'Bulgaria'),
    ('1c1ef2f4-7fbe-58dc-9baa-c813d81bd24b'::uuid, 'Bulgaria'),
    ('64ed8d9e-398a-58f8-820f-75823a11d826'::uuid, 'Bulgaria'),
    ('5c209c05-004e-536e-ab74-e94d63bff76f'::uuid, 'Bulgaria'),
    ('ac7886d2-983f-57d4-a4ca-af4dcbecedac'::uuid, 'Bulgaria'),
    ('6b71b978-6a6d-500b-9736-82b73b6de6f9'::uuid, 'Bulgaria'),
    ('4c58a1c2-d032-5d99-9316-38493f8acd4b'::uuid, 'Bulgaria'),
    ('98273148-ffd0-5281-bd1f-a666b10f3adb'::uuid, 'Bulgaria'),
    ('a8ef1da4-ed9c-53cb-9ab1-f4dfbb917486'::uuid, 'Cambodia'),
    ('cd275499-ded8-5eb8-8cbe-80e74785c522'::uuid, 'Cameroon'),
    ('99ae877c-ac60-5579-be97-99ec40fdd4bb'::uuid, 'Congo'),
    ('b87c4f76-5e32-5b19-babd-588212737746'::uuid, 'Croatia'),
    ('a284e8f5-4c67-5703-84fa-7f655614efd4'::uuid, 'Croatia'),
    ('52af60d5-b91a-5116-8793-f21577cf48a2'::uuid, 'Croatia'),
    ('7e814670-c70f-5fdf-b63b-b59934349932'::uuid, 'Croatia'),
    ('bcc5b81f-396b-5b31-b302-fd845b3ca5cc'::uuid, 'Croatia'),
    ('29e98784-e92a-52ae-9988-70fb66d6c2f4'::uuid, 'Cyprus'),
    ('d2e8499f-f8b0-525d-a3ed-d77c837583b2'::uuid, 'Cyprus'),
    ('ca1789ff-d574-549a-b348-f1a902cc686a'::uuid, 'Cyprus'),
    ('72a65e51-db2e-5664-912c-a9744d8391e0'::uuid, 'Cyprus'),
    ('a848762c-f1d7-5ea7-9c03-a60198b2a2bf'::uuid, 'Cyprus'),
    ('d2d14e13-7ca6-57dd-976b-2bd71172d31c'::uuid, 'Czech Republic'),
    ('2ab42cf7-e52b-5e92-adc0-5837838c8d80'::uuid, 'Czech Republic'),
    ('90733dc3-432d-5628-92f9-d5ffbb39519d'::uuid, 'Czech Republic'),
    ('3a8796a8-3562-5b74-a2c1-02abc40d39d0'::uuid, 'Czech Republic'),
    ('3bbc56c7-e610-5111-8c52-96de2eea4a7d'::uuid, 'Czech Republic'),
    ('de92306b-0cff-5601-b632-34446d83d9b2'::uuid, 'Czech Republic'),
    ('424fd971-a3a5-5b93-80db-613fdf7e363a'::uuid, 'Czech Republic'),
    ('04febbd7-1b02-5977-9184-278f2ade7afb'::uuid, 'Czech Republic'),
    ('77c325d9-d093-5b48-8f11-9236a4fbbbeb'::uuid, 'Czech Republic'),
    ('ace5aa93-d812-504d-bac1-4db6a6a2f9c0'::uuid, 'Czech Republic'),
    ('470096ec-9078-5910-a540-cb6e2e2665c0'::uuid, 'Czech Republic'),
    ('f768d2ad-998b-5cb4-8cc5-024eb154472c'::uuid, 'Czech Republic'),
    ('f7c97929-4b56-5d4f-b39e-b8e7dea5b2c4'::uuid, 'Czech Republic'),
    ('670e869b-c7d9-5ae6-b2aa-64304b759b11'::uuid, 'Czech Republic'),
    ('f320b1c5-a18f-5d35-acb2-401a5627ac20'::uuid, 'Czech Republic'),
    ('8d424b14-5649-52b7-ae3c-e79f66d0105d'::uuid, 'Czech Republic'),
    ('f2413f20-f77d-54c3-a8d9-35570d1b5f35'::uuid, 'Czech Republic'),
    ('4e8c0f8f-d8e8-565c-9d60-fa5c55460d20'::uuid, 'Czech Republic'),
    ('7bfef659-dd9b-5afb-943a-2dc7ae930fac'::uuid, 'Czech Republic'),
    ('70d38640-d50e-5d1a-bb6b-9b85b57ce8cf'::uuid, 'Czech Republic'),
    ('bec29570-17a3-5b9e-86e2-6a94b797ba7e'::uuid, 'Czech Republic'),
    ('6f0f13a9-537f-5c69-98bd-1014fb7e3c0b'::uuid, 'Czech Republic'),
    ('e18b763e-2056-5622-aa52-0aab3021e05a'::uuid, 'Czech Republic'),
    ('f4bd0b52-e364-54cb-9618-fd5bc66929a8'::uuid, 'Denmark'),
    ('3b13d9be-367c-5563-bac8-b42eb44169ca'::uuid, 'Denmark'),
    ('f052a8c3-e281-50ab-8a79-4f3c262765a7'::uuid, 'Denmark'),
    ('92ef7a19-aa93-5758-a223-94dc1d3b46e3'::uuid, 'Denmark'),
    ('60b96975-a596-5000-a680-043c34e8392c'::uuid, 'Denmark'),
    ('e4570cfc-dddf-5e49-9e57-a92b70cde66b'::uuid, 'Denmark'),
    ('2c2bcda8-43ba-5f59-973b-f9e65f32dd97'::uuid, 'Denmark'),
    ('40d92ff0-f02f-5fa2-b5b8-22f392ae0233'::uuid, 'Denmark'),
    ('35f55eb7-cc9e-5fd3-bae7-3341206aecba'::uuid, 'Denmark'),
    ('8803b2e2-3289-5391-a350-a898c7ed6710'::uuid, 'Denmark'),
    ('e13d3e5a-f15b-5087-8d66-3d16c711506f'::uuid, 'Denmark'),
    ('1d07fbaa-445a-5685-a555-ca4be798e423'::uuid, 'Denmark'),
    ('85cd0d85-8fc5-52fd-b048-ec2e562ab02c'::uuid, 'England'),
    ('9648865b-e6be-56cf-9c84-fefa3cb3f978'::uuid, 'England'),
    ('340f11d0-75dc-5422-820d-21c8a2d10604'::uuid, 'England'),
    ('1179b5db-2e2f-5b0b-9b16-41c00c8af620'::uuid, 'England'),
    ('edd9a29a-13b2-5a98-835c-ae7510fdd86d'::uuid, 'England'),
    ('85ca16ef-6163-53de-a7c8-9b3519cd8dc4'::uuid, 'England'),
    ('771e21c8-7ff5-59dd-bc65-7d981161ec73'::uuid, 'England'),
    ('86c10c81-3dfc-5f6e-b39c-e84c65896f0e'::uuid, 'England'),
    ('e6b026ec-7131-570f-bcd8-094184de35f7'::uuid, 'England'),
    ('b210e32c-d662-5fdb-8ae6-2d228aed14de'::uuid, 'England'),
    ('80ffc7c6-a09b-5730-b1ed-bad7b2135d48'::uuid, 'Estonia'),
    ('afac8c14-5ddb-54e1-8630-adf96d4fe99e'::uuid, 'Finland'),
    ('0ad2893e-de34-5fc3-b0bf-846cc5635c50'::uuid, 'France'),
    ('3b8b50dd-6d2a-5a87-83a6-0513b38be178'::uuid, 'France'),
    ('017a5a43-6d1f-502b-9a7d-271faffc6bbd'::uuid, 'France'),
    ('bbe19fbf-89a6-5c20-9bf6-60ef4f66b3c5'::uuid, 'France'),
    ('09d2764f-8b94-5561-8ba4-0b12ae1758f1'::uuid, 'France'),
    ('a42f46dd-6fb9-5b22-832f-72450402f3f0'::uuid, 'France'),
    ('1dc6be0e-f04c-5827-bcab-8b7cfc95fba1'::uuid, 'France'),
    ('702eba5e-4699-557b-be69-d3b4ae97241b'::uuid, 'France'),
    ('79a29e9c-a2e2-5136-b48e-efa2fde7ec29'::uuid, 'France'),
    ('681cfc0a-60ea-51f4-b60a-a1fcc328156d'::uuid, 'France'),
    ('cca9e74f-b65a-5a1a-ae4c-8b91220d4cd5'::uuid, 'France'),
    ('e717bf95-e56f-5871-a32d-b5b6a2632aa7'::uuid, 'France'),
    ('4efdae95-196d-5aed-ab1c-df7acda357f8'::uuid, 'France'),
    ('b58756cf-2b63-564f-9ab9-64d2f7f4005e'::uuid, 'France'),
    ('01dd0071-9dff-51a9-9ee8-ea0be898c49e'::uuid, 'France'),
    ('155ea518-2454-50f7-be88-7743093d57eb'::uuid, 'France'),
    ('acd1c9ad-48fb-5c7c-9a75-d46c83a2e59e'::uuid, 'France'),
    ('aa72103e-8034-57ec-9e2e-1def1104d469'::uuid, 'France'),
    ('398c6df2-6f2c-55e7-8f64-de451dcdb3f6'::uuid, 'France'),
    ('97ca4207-9f22-5702-b116-81fdeade7703'::uuid, 'France'),
    ('7ed6a6b6-3cce-5d9e-ab8a-a5e59d44b0d3'::uuid, 'France'),
    ('7dbbcfba-5ce3-5d02-b52b-3cf801db60c9'::uuid, 'France'),
    ('bb0f447f-cd27-55e0-a91c-1cc296f96daf'::uuid, 'Georgia'),
    ('2759f9f2-2b96-5e5a-bf51-0d539644e653'::uuid, 'Germany'),
    ('60805a5e-7372-5f2a-b7e4-86ee2e9f0514'::uuid, 'Germany'),
    ('c30bcd0c-51b4-59c5-ba25-3f94c239bd0f'::uuid, 'Germany'),
    ('04751eb7-48e2-58f3-b4dd-21f228e994ea'::uuid, 'Germany'),
    ('1f5748a1-ed82-5275-ae85-7128cdfcfc9b'::uuid, 'Germany'),
    ('c8d6c294-ca79-5a05-9fa5-c3d64232e3d1'::uuid, 'Germany'),
    ('d42f9339-dc6c-5e4a-8d83-b66ab33e2e1e'::uuid, 'Germany'),
    ('19b59125-f3b1-5888-933f-fe16b8550c2c'::uuid, 'Germany'),
    ('e07ff2e5-4070-50be-898d-13a1badcc022'::uuid, 'Germany'),
    ('59d9421f-02f4-5215-ae35-49dd7cdfb0a2'::uuid, 'Germany'),
    ('2e0e2657-2018-5a94-a4e6-82061acde23f'::uuid, 'Germany'),
    ('e7b54ace-46d5-5a98-a401-820db8ef182c'::uuid, 'Germany'),
    ('8db6f1a1-5a79-52ee-828e-4382363c6cee'::uuid, 'Germany'),
    ('d2946b5e-b004-5ed8-8a22-8ea295291cd1'::uuid, 'Germany'),
    ('603e0970-4827-55d1-a25c-6fa389dd89ab'::uuid, 'Germany'),
    ('b2459509-e7b6-5fd4-8cb5-b62939ab92e0'::uuid, 'Germany'),
    ('11c6ccaf-521b-54e9-b122-fa617fe91bc4'::uuid, 'Germany'),
    ('7f8b5e30-c2fd-5872-b59e-ada36c3ae794'::uuid, 'Germany'),
    ('125d0608-fd8c-576d-80bc-db91ad82a793'::uuid, 'Germany'),
    ('198ed53b-b8c8-5701-92a2-a9c734927875'::uuid, 'Germany'),
    ('9265ea5b-c103-5f4d-acad-06d9c31a8b64'::uuid, 'Germany'),
    ('d5a9f019-1da0-51e0-ae34-714d61239d58'::uuid, 'Germany'),
    ('036e1c57-8623-57fe-9d8e-fc98fadd2cf0'::uuid, 'Germany'),
    ('1c0e1f51-3584-552a-99a1-1d7745667803'::uuid, 'Germany'),
    ('7cdf8b3c-0fd7-5a97-bba8-6c3f0730493a'::uuid, 'Germany'),
    ('1f97ce3a-2505-5fe9-8d11-a1e2a83ab41d'::uuid, 'Germany'),
    ('60d70bb4-b28e-5c5f-9f31-12c208205476'::uuid, 'Germany'),
    ('8828c923-da4f-5d5d-a21e-3c7028bd9e75'::uuid, 'Germany'),
    ('946ddd2c-9f67-5ef8-98ba-376a9325a58c'::uuid, 'Germany'),
    ('70cc0850-0b40-5732-aa37-0da9538abe5c'::uuid, 'Germany'),
    ('df358bbc-32a1-54d4-ab8c-95355281a582'::uuid, 'Germany'),
    ('d2628f38-32d6-5e22-9ece-96a8e233e20d'::uuid, 'Germany'),
    ('8d72f632-a468-5579-bf3a-6ddc20cfcc44'::uuid, 'Germany'),
    ('e69a715e-f2d7-5ae4-9092-3cdf02abdfbe'::uuid, 'Germany'),
    ('0b83de08-d746-50ef-a745-ac487d3eccf3'::uuid, 'Germany'),
    ('3c7794ab-72bd-5b2a-897c-9460699b2d25'::uuid, 'Germany'),
    ('b307c089-4198-56f7-b0bf-fcab72abeb9d'::uuid, 'Germany'),
    ('d0e94845-265e-5c19-b57a-7af2e70c1428'::uuid, 'Germany'),
    ('72ce96a4-fe17-538f-a6cf-dd4e449180f0'::uuid, 'Germany'),
    ('7a2fdcdc-2877-5704-aad4-28c86f8e3710'::uuid, 'Gibraltar'),
    ('f5c12735-3c31-5773-b22d-b226e6755d0d'::uuid, 'Greece'),
    ('0165e34f-62cd-56e0-afa6-fed9f3e751ac'::uuid, 'Hungary'),
    ('8c794602-dd50-57fb-9d38-ebc8c08f716b'::uuid, 'Hungary'),
    ('1c10cf04-30e5-5a82-a8f9-aec0c64ce6e2'::uuid, 'Hungary'),
    ('3a1e68b9-2f68-553d-890c-c6405c5a39f6'::uuid, 'Hungary'),
    ('731d8a75-ad0c-5b1d-b765-7426eda806eb'::uuid, 'Hungary'),
    ('83777aaa-757c-502b-9e96-6c4efbca7d6c'::uuid, 'India'),
    ('1173294a-e505-5f6c-bdb2-5f128b11dd53'::uuid, 'India'),
    ('8dd6e99f-02e9-5b72-87db-a57841206075'::uuid, 'India'),
    ('c0f025fa-15a9-5a47-8141-84004c9ab2ef'::uuid, 'Indonesia'),
    ('1f8adf0c-8ebd-5674-bf3e-351ac2f72011'::uuid, 'Indonesia'),
    ('1be04fb1-b72b-5f9d-9f9e-9d2532e6e909'::uuid, 'Israel'),
    ('e21bfb27-ed53-5b16-937c-ae1412ef756e'::uuid, 'Italy'),
    ('73e3993c-4096-5dbf-bf36-c404b22d493f'::uuid, 'Italy'),
    ('f7248295-315e-53eb-870d-a00f5cce7131'::uuid, 'Italy'),
    ('c5b0d6fc-bf8b-58de-8d88-905751a93e5b'::uuid, 'Italy'),
    ('785590d9-4cec-5f63-a48e-60a8d005da77'::uuid, 'Italy'),
    ('9d41f494-54ee-5b87-9521-2666c92a703c'::uuid, 'Italy'),
    ('3f3ce60c-f1bc-5bcc-8cff-6939dbbf78b2'::uuid, 'Italy'),
    ('4e238386-b735-56c4-84d3-59040a6c288c'::uuid, 'Italy'),
    ('28d787fa-f497-5544-bd93-405eeeb774a6'::uuid, 'Italy'),
    ('c28ccdbc-ab36-5f9c-942d-dc35279a3e9d'::uuid, 'Italy'),
    ('e2ea6d35-f97e-50d0-bca4-927e239cf344'::uuid, 'Italy'),
    ('d9a10c55-15f7-5e2c-8976-760098928385'::uuid, 'Italy'),
    ('7938ae5e-f50e-5506-a850-84765529a52e'::uuid, 'Italy'),
    ('b9fb0f04-7383-508d-92eb-f62cc1853f7c'::uuid, 'Italy'),
    ('3cccb019-da27-56b1-b902-4a7958b9d669'::uuid, 'Italy'),
    ('ec10f90a-5275-5a37-ad8c-83883b66b68f'::uuid, 'Kosovo'),
    ('2d5c160d-543b-5a84-ab39-783b89b50f9d'::uuid, 'Kosovo'),
    ('6d80f2a7-2ffb-50c7-8c5d-bb1b74dd1fdc'::uuid, 'Laos'),
    ('5c66fb9c-1b6e-5c6f-b9e0-cdf0f69e4421'::uuid, 'Latvia'),
    ('01373cfc-9501-5629-bf95-7a1f2cc979ff'::uuid, 'Latvia'),
    ('0a5d1bd8-2a70-51ff-b692-69630a364853'::uuid, 'Latvia'),
    ('eb563574-bc6a-57ee-98b9-7c8b8ff4b40d'::uuid, 'Libya'),
    ('4b5bb689-3627-533e-9d54-3fd484bb5a02'::uuid, 'Libya'),
    ('53abc690-f2a0-5483-a576-6463ac51695d'::uuid, 'Libya'),
    ('ca850731-4d10-568a-b804-326b56cc845d'::uuid, 'Lithuania'),
    ('ead445b5-fbc0-5d84-be22-92968b281527'::uuid, 'Lithuania'),
    ('1e1dd073-6a0d-57f9-8e18-4bedb8b4deca'::uuid, 'Malaysia'),
    ('bdb4c254-ea7e-5942-ae3a-4734347947b1'::uuid, 'Malaysia'),
    ('b1c9dbd4-7e2a-5ad1-80f3-e39e74759a15'::uuid, 'Malaysia'),
    ('e02c0180-7318-5c61-a103-94e1e42e4b79'::uuid, 'Mali'),
    ('3c91a462-9ae3-5797-bd49-62cc55d4f113'::uuid, 'Mali'),
    ('68b5252e-b7fd-545d-9b38-2bfc172ab2f1'::uuid, 'Mexico'),
    ('e61485d4-ea4e-5c1a-af54-46de4d0549a8'::uuid, 'Mexico'),
    ('59733008-9933-5c5d-ac18-798d30a839be'::uuid, 'Mexico'),
    ('bdd9a05a-8c97-59e3-8442-6422d5022239'::uuid, 'Mexico'),
    ('f3638a76-45bc-57f3-8039-bd32f88baa19'::uuid, 'Montenegro'),
    ('1be45353-4f9a-5ee8-8f11-22813777ac34'::uuid, 'Montenegro'),
    ('b94c661b-a3e1-58bb-8bca-c645400d6d85'::uuid, 'Netherlands'),
    ('3ecee774-e81c-5a6a-aaef-158ba359d16e'::uuid, 'Netherlands'),
    ('925cdb2b-62b1-5d04-9c99-74085fb29edd'::uuid, 'Netherlands'),
    ('d88b9e06-7e88-5dcf-aeda-fcf3e3a18e52'::uuid, 'Netherlands'),
    ('333344c9-773e-5658-a90a-dfeaff867aea'::uuid, 'Netherlands'),
    ('fc9c76b6-224c-5bbe-8bda-630605fd0396'::uuid, 'Netherlands'),
    ('3d035df3-6298-5e17-822a-f8ad9f5267f0'::uuid, 'North Macedonia'),
    ('ad10acd1-149c-5af5-b184-68e8c676dad3'::uuid, 'North Macedonia'),
    ('0335e4c9-fb9e-5b2a-b32e-de012fc2452d'::uuid, 'North Macedonia'),
    ('2cb75aac-db94-56cf-84e5-9d75d7525cc5'::uuid, 'Norway'),
    ('65359277-bb94-5062-9cd6-20a5ef7f44d4'::uuid, 'Norway'),
    ('9fe516e7-22b0-5949-9d1d-e02fdefaa515'::uuid, 'Norway'),
    ('cea8e365-fcb3-5ae6-8326-bba8d39ee451'::uuid, 'Norway'),
    ('7e1d2300-e20f-52c1-81cb-26f73826a47a'::uuid, 'Norway'),
    ('3e28b767-77c4-5012-9918-69a7b2c788f0'::uuid, 'Norway'),
    ('64854b6f-39bb-5900-afdb-8b544b2c3455'::uuid, 'Norway'),
    ('7f43e3ed-8b5c-5235-985e-f044cbb497ab'::uuid, 'Norway'),
    ('a4cadf50-7630-55f6-8c01-216c39354b8f'::uuid, 'Norway'),
    ('f64cb150-ae09-5691-857a-edaf7aaeccc5'::uuid, 'Norway'),
    ('10a82470-09d4-5e28-abcc-21a512e1230c'::uuid, 'Norway'),
    ('810619f4-5986-52fa-bb5d-86cc8bb89973'::uuid, 'Norway'),
    ('1e566fec-cf9b-5730-acb9-1db22d8ab72e'::uuid, 'Norway'),
    ('6a7ea3da-abdd-5f51-84ef-7347f056c942'::uuid, 'Oman'),
    ('4b1e92bf-4782-54f7-acb3-11043291b7f8'::uuid, 'Peru'),
    ('ccdbd5b4-0e2e-55bb-a212-16048a9e003e'::uuid, 'Peru'),
    ('42c9f27e-83e3-5f10-a18d-8cc5778e633b'::uuid, 'Philippines'),
    ('4b99750d-18b3-55dd-aefa-980a6f0337b1'::uuid, 'Poland'),
    ('0bb8b99b-3e29-5399-94d2-810ecf0b95e3'::uuid, 'Poland'),
    ('39c8b28c-9d05-5f4d-96f9-d84dfe315bbb'::uuid, 'Poland'),
    ('a66ca71a-1011-5433-9283-a470c4705dc1'::uuid, 'Poland'),
    ('367c0fb0-68e0-5c47-9c68-e6772dd3dc01'::uuid, 'Poland'),
    ('60c8894c-aa8d-5da7-a6fc-536b3e8c9ed5'::uuid, 'Poland'),
    ('d4c3919f-ad49-53d7-9e28-7a77db02d49e'::uuid, 'Poland'),
    ('efb4a560-568a-5f18-838c-3868749d8f75'::uuid, 'Poland'),
    ('edcae782-22c2-5bcf-bec3-78b4b3ccafc1'::uuid, 'Poland'),
    ('4672b5bb-ce1a-5609-b6da-5b2907b2849a'::uuid, 'Poland'),
    ('a5702419-d5d5-55c1-a37e-4e31419fae4d'::uuid, 'Poland'),
    ('2c1cdb26-09c5-5134-8efd-eb5e21dccb0b'::uuid, 'Poland'),
    ('9298585d-df36-5164-975a-6337b978dc28'::uuid, 'Poland'),
    ('dccbdcf0-8ba1-53e6-8c23-b5429914ce1f'::uuid, 'Poland'),
    ('fe8c5fae-eee2-561f-bfe0-0cf376730255'::uuid, 'Poland'),
    ('99e141ca-d960-5d72-8e82-c7ec29df010e'::uuid, 'Poland'),
    ('52dbf608-fd2f-5ed7-974f-ac44f90284f7'::uuid, 'Poland'),
    ('3a7a3d60-5937-5a7f-a90f-4d077c47851f'::uuid, 'Poland'),
    ('d3439e74-2963-50a3-af7c-a629ed34dc86'::uuid, 'Poland'),
    ('3b0fdbf9-2f3c-5c26-9267-b2598303f7a4'::uuid, 'Poland'),
    ('892f57e2-779a-51fc-9822-53004e65d2c4'::uuid, 'Poland'),
    ('bed30904-4e17-5c3b-94d7-5f1d0faf6c80'::uuid, 'Poland'),
    ('79d1a9ec-cc13-591d-94b0-06cd8f7aff4f'::uuid, 'Poland'),
    ('5c3a9bef-4c3c-57f3-ab3a-8dfcd6209c19'::uuid, 'Poland'),
    ('f195ae48-3e4a-507d-997d-466ca4258f64'::uuid, 'Poland'),
    ('74e5aa83-00c0-5dcf-9520-0582f6757d72'::uuid, 'Poland'),
    ('6757cb74-be3e-5326-b04d-2a2ec41e57cf'::uuid, 'Poland'),
    ('466c3e2e-b8ed-5355-9395-c493a7f9f3a6'::uuid, 'Poland'),
    ('222f78b6-8858-5ecf-b0a8-dda3013f1808'::uuid, 'Poland'),
    ('2c8b67ae-8403-5fc1-8e67-cca34d8ba10e'::uuid, 'Poland'),
    ('62f58608-c210-5337-a114-013a1739b25a'::uuid, 'Poland'),
    ('92e1ccbc-2401-545f-b871-0027090169b4'::uuid, 'Poland'),
    ('61a3a4b3-df5d-541a-bbc1-d4c041be431f'::uuid, 'Portugal'),
    ('13f22959-5f51-5746-924d-a91ad10f0a8e'::uuid, 'Portugal'),
    ('b35dc379-97de-5452-b3e0-c944ed8cb581'::uuid, 'Portugal'),
    ('217a12d8-4b71-5f49-b6f7-ed9b0c8da0df'::uuid, 'Portugal'),
    ('8093f1c8-75a4-514b-b205-42bd89c0e035'::uuid, 'Portugal'),
    ('df95cc4c-af84-556d-956a-28433fd77462'::uuid, 'Romania'),
    ('ee5f4068-75ea-56b8-9944-650790aab1bf'::uuid, 'Romania'),
    ('527e2d0d-30e9-55ff-9134-d073148ff6d0'::uuid, 'Romania'),
    ('54f52b1a-4e0f-51ad-9a62-837d9042639a'::uuid, 'Romania'),
    ('c6da1f14-b300-5161-9c14-827ad82f185d'::uuid, 'Romania'),
    ('c5b6bf47-9c10-5794-84e6-2509bd043a9b'::uuid, 'Romania'),
    ('201be98a-f442-5824-bf55-d101a9c0560a'::uuid, 'Romania'),
    ('ce882c1d-fc25-5e08-84cc-82d8bb9e44b8'::uuid, 'Romania'),
    ('635d3200-d42a-531e-bc98-e608afcfd50d'::uuid, 'Romania'),
    ('b6217c38-a33a-56a8-a404-9693e107fe81'::uuid, 'Romania'),
    ('5121ddec-f41c-578c-bc44-a319116c8102'::uuid, 'Romania'),
    ('c7b0c99f-6b25-57b7-b5ff-e06fae7685e9'::uuid, 'Romania'),
    ('e164042c-9600-56e6-844a-1cd7067d067a'::uuid, 'Russia'),
    ('6e035679-bbfa-5095-ae2c-54150de20b72'::uuid, 'Russia'),
    ('8fb71411-dc50-5b66-9fc4-d9808c42984f'::uuid, 'Russia'),
    ('a4d0f78d-aa67-5d53-86a5-e972d0e4c9b4'::uuid, 'Russia'),
    ('1ac7d3a2-e61a-5603-8861-bec15d3361cd'::uuid, 'Russia'),
    ('039aa215-b8b2-5fbe-a1f2-cbd2a95a0755'::uuid, 'Russia'),
    ('6549f0a5-90df-5f5c-804b-f42697dd8f1c'::uuid, 'Russia'),
    ('cea43fb9-01a1-56ea-b5f8-d4e1fc5b8a73'::uuid, 'Russia'),
    ('f25fa7e6-d7b2-563e-b5af-894504c05351'::uuid, 'Russia'),
    ('a14de05b-e4b7-558d-be49-4a4e58888caa'::uuid, 'Russia'),
    ('3ca3609e-21db-5e9f-84b2-fe823c2608f9'::uuid, 'Scotland'),
    ('7f74a857-e734-505d-b66c-333e341fbf8f'::uuid, 'Scotland'),
    ('c5159f3e-aa5c-5aa2-8715-42520178fcbc'::uuid, 'Singapore'),
    ('7e213322-1611-5e19-9fd2-d6c44f44280c'::uuid, 'Singapore'),
    ('6fa36c8e-141f-5e52-a192-266a7b4b9e92'::uuid, 'Slovakia'),
    ('e720cbe8-301a-5c02-8019-8e4b6d7a618f'::uuid, 'Slovakia'),
    ('3f542f49-51c2-5b1b-a248-7ac6d29a81f9'::uuid, 'Slovakia'),
    ('ede9a0ef-b506-5ca8-bce6-5c1cb6311b7e'::uuid, 'Slovakia'),
    ('a7ba1f1c-ea74-5586-afad-c7b9c1012151'::uuid, 'Slovakia'),
    ('231a0908-d5c6-5c3b-92e5-42e484fb4216'::uuid, 'Slovakia'),
    ('ada809bd-6ffc-54c9-b75b-9165ecc9c133'::uuid, 'Slovakia'),
    ('ce0a0fd2-9b97-5d95-81d7-a87d3834335a'::uuid, 'Slovakia'),
    ('8a4bef52-93a0-5a68-8fb6-3644b629d294'::uuid, 'Slovenia'),
    ('13870b65-14f6-532e-a2bb-f7d7687bd329'::uuid, 'Slovenia'),
    ('3c597fcb-cdcb-5a4a-9aed-27ed77a0bfbd'::uuid, 'Spain'),
    ('af4e7189-2a4b-5a1d-824f-32ec382623e1'::uuid, 'Spain'),
    ('7adf5562-7bb3-5d91-8cb3-7d4ca15c2a2b'::uuid, 'Spain'),
    ('eebc18bc-9c88-5be3-9aea-2e49c29ef3b0'::uuid, 'Spain'),
    ('c582622a-9cc7-5249-a79b-7012bf10f35b'::uuid, 'Spain'),
    ('1a5dbd80-6d33-5cd2-8396-ed788a5a9486'::uuid, 'Sweden'),
    ('882918dc-df84-513e-9e1c-b2e9883d626c'::uuid, 'Sweden'),
    ('179b095d-6c8f-5d2a-a343-26a207a3d129'::uuid, 'Sweden'),
    ('95a94154-143d-53d5-9d7d-b893c52bb454'::uuid, 'Sweden'),
    ('237c5ba3-4c8b-59f3-9a77-554932d71b3b'::uuid, 'Sweden'),
    ('c8df3dfe-3471-5f8f-88c1-5498b1fc7bda'::uuid, 'Sweden'),
    ('d160817b-1f9a-55de-9b71-09489d991a47'::uuid, 'Sweden'),
    ('ab4dd819-5a58-5032-a5af-23c2100f4fc4'::uuid, 'Sweden'),
    ('6cd10c6a-369a-56d3-998a-4b09ef6d8489'::uuid, 'Sweden'),
    ('2a2357d2-6c6f-5d96-9b8a-ffc99c4c287d'::uuid, 'Sweden'),
    ('b71d0842-a73d-5424-bc09-180383218b93'::uuid, 'Sweden'),
    ('9ff303c4-9054-5dd7-a3b1-8e81bf7c71e1'::uuid, 'Sweden'),
    ('8b5d9e0a-62f2-5c9e-903b-3a2c6d7559fe'::uuid, 'Sweden'),
    ('030aaf0e-3798-5774-8b9c-62f97a331b35'::uuid, 'Sweden'),
    ('e6a306f8-7259-563c-b848-8da75aa04104'::uuid, 'Sweden'),
    ('e5ac699f-3990-5c3b-b056-112505c576a2'::uuid, 'Sweden'),
    ('ea446aed-da18-56ab-9de4-13e31b2751e9'::uuid, 'Sweden'),
    ('40c22465-3ada-57f0-9b08-6ed629bf0ce5'::uuid, 'Sweden'),
    ('44abd5f7-8ad6-58d4-805d-6c4bcc2a9b14'::uuid, 'Sweden'),
    ('07b1f35a-9fbf-51ff-b2c6-069bd608a0a9'::uuid, 'Sweden'),
    ('edc197b5-d09d-58a0-ab33-70f32a304982'::uuid, 'Sweden'),
    ('fab0dbf1-8130-5382-8f6a-346287470ef7'::uuid, 'Sweden'),
    ('abdaa20d-4df9-5dac-81d9-357007232fb4'::uuid, 'Sweden'),
    ('970ce93c-0793-596b-8305-b8abe6ed47c6'::uuid, 'Switzerland'),
    ('7dc92bb7-394a-5ba8-b518-ac0d5e15122b'::uuid, 'Switzerland'),
    ('4e282294-066a-50d4-bff4-4f881e2a0b1e'::uuid, 'Switzerland'),
    ('8acaa7f9-03da-5564-b9d0-7f77dfafb27a'::uuid, 'Switzerland'),
    ('440b6f89-e8c1-5687-a043-79e2e9e3898b'::uuid, 'Switzerland'),
    ('8bef9555-00a3-54ce-a045-0805dacbbab2'::uuid, 'Switzerland'),
    ('e27a36fc-a61e-578a-af36-d8a9d2cc9cc1'::uuid, 'Switzerland'),
    ('42be4516-99c6-5fa9-864d-331b4902dc28'::uuid, 'Switzerland'),
    ('15a67e57-2775-5fa2-b1b7-5959c9cb958e'::uuid, 'Switzerland'),
    ('449a7a7c-0494-5a89-a824-91303c97db58'::uuid, 'Switzerland'),
    ('8180279d-6687-54d4-93ae-5a7848b264ff'::uuid, 'Switzerland'),
    ('bda98309-54aa-5cb2-bffa-f1f2dbd66f79'::uuid, 'Switzerland'),
    ('9dcc02a8-4d8e-5f0c-b5b3-1f4238b1f880'::uuid, 'Switzerland'),
    ('d5fd00b8-c9b5-5daa-9470-d5fcaa773a01'::uuid, 'Switzerland'),
    ('f75d3c49-5258-582a-8291-dc0a965abeba'::uuid, 'Switzerland'),
    ('ec292960-89bd-5db7-8766-5a7ad4a9b02c'::uuid, 'Thailand'),
    ('7d01d68d-7eb6-5521-994b-d1e94d32ded4'::uuid, 'Thailand'),
    ('579aef40-efec-508c-b5fe-7e34073f5b01'::uuid, 'Thailand'),
    ('e84a2b19-70c9-5aa8-8375-1aa0b8c2ef18'::uuid, 'Trinidad and Tobago'),
    ('3a78090a-e5ee-5fbf-a418-065f7440468e'::uuid, 'Trinidad and Tobago'),
    ('9da6c531-e068-5770-a69c-7a0318146114'::uuid, 'Trinidad and Tobago'),
    ('79f453be-149e-59cb-b61e-0289addbb45e'::uuid, 'Turkey'),
    ('fa588933-5f15-58b1-b2a9-2f32cf29d610'::uuid, 'Turkey'),
    ('f6e212ec-b67d-52d7-ab67-3fdf68b29bcb'::uuid, 'Turkey'),
    ('f04f6af2-44b7-55fb-9d52-73db31df36a6'::uuid, 'Turkey'),
    ('2c24e1bc-3c4d-5bac-a5f6-5e22fec6461d'::uuid, 'Turkmenistan'),
    ('e63a0575-c080-5f53-b235-d8404429b53b'::uuid, 'USA'),
    ('8f6cf1c9-e994-5102-8cd4-8e97061c80f7'::uuid, 'USA'),
    ('a1f02645-a2bf-5ee7-939d-2c875b217bf0'::uuid, 'Ukraine'),
    ('caa269fc-727e-5c30-84fa-838ca1fbe7f4'::uuid, 'Ukraine'),
    ('396e7f07-35ba-523c-96cd-4d6e55281a02'::uuid, 'Ukraine'),
    ('3aff233e-94a1-53bb-9ffe-9d59a6a0fd6d'::uuid, 'Ukraine'),
    ('2d68e1fe-026e-543b-9fcf-8e7763c3035c'::uuid, 'Ukraine'),
    ('3f466d40-6dde-57fa-ba98-c45af048bd8a'::uuid, 'Vietnam'),
    ('6bee7e39-e847-54ae-a430-5e97269b65bf'::uuid, 'Vietnam')
) v(team_id, country)
WHERE t.team_id = v.team_id AND t.country = v.country;
