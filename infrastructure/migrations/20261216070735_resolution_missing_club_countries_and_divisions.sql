-- matchforge-release: {"effect": "DATA_MUTATION", "previous_build_compatible": true, "reason": "Populates missing country on product_teams that participate exclusively in competitions of one domestic country (excluding cross-border clubs) while preserving origin_country unchanged, and corrects 5 mis-numbered domestic league divisions in product_competitions. No team IDs, mappings, admissions, fixtures, merges, or settlements change."}
-- +goose Up

-- Preserve origin_country before updating displayed country so ORIGIN_ANCHOR derivation never changes.
UPDATE football.product_teams t
SET origin_country = coalesce(t.origin_country, t.country),
    country = v.country,
    updated_at = statement_timestamp()
FROM (VALUES
    ('80ec1d74-7246-5692-86ee-7411e4a52031'::uuid, 'Algeria'),  -- AS Ain M'lila
    ('e32bbb72-6ab8-5736-98b2-1b2e3c1c2137'::uuid, 'Algeria'),  -- CA Bordj Bou Arreridj
    ('78c7e4c0-4492-5200-b1e5-aae624cc7ffd'::uuid, 'Algeria'),  -- CR Beni Thour
    ('08e9bd28-1ed0-5cf3-9eaf-cdc76674317c'::uuid, 'Algeria'),  -- CR Temouchent
    ('397ce021-baf0-585f-bd68-ae279f491993'::uuid, 'Algeria'),  -- ES Ben Aknoun
    ('ddbb83fd-b5af-5666-a34f-d999530cced9'::uuid, 'Algeria'),  -- HB Chelghoum Laïd
    ('11785595-db3a-50a6-9b66-f17c3f6b1f15'::uuid, 'Algeria'),  -- JSM Skikda
    ('5ae36948-d7f4-5a45-8490-67963167d387'::uuid, 'Algeria'),  -- MB Rouissat
    ('2daf42a7-85e4-5ffe-ab3b-d3445db9f2bd'::uuid, 'Algeria'),  -- NA Hussein Dey
    ('814c2401-9af3-50d9-8e1a-e6fd8cecf0e4'::uuid, 'Algeria'),  -- Olympique de Medea
    ('b6b32008-113e-5d6c-8918-69979b2c06c6'::uuid, 'Algeria'),  -- RC Arbaâ
    ('30a8cde0-a0c1-5ce8-9916-ed430b8383c2'::uuid, 'Algeria'),  -- RC Rélizane
    ('550ceaa4-4f71-5fb8-bcbc-9258be8fc9a5'::uuid, 'Algeria'),  -- US Souf
    ('8e2eb4ed-2490-5dd6-af16-e7b88ec75928'::uuid, 'Algeria'),  -- USM Bel Abbes
    ('48d1e572-d17a-5ae6-b8b5-67a0a2e709ff'::uuid, 'Algeria'),  -- WA Tlemcen
    ('8d88c1b2-14bb-5906-9c76-d37487c4bca3'::uuid, 'Andorra'),  -- Atletic Escaldes
    ('bba091d5-0442-5e53-855d-bb2a4d1cf6a3'::uuid, 'Andorra'),  -- Esperanca
    ('4935a891-d96d-59c9-8a3f-eb69cda57a51'::uuid, 'Andorra'),  -- Penya
    ('244a0b50-18c0-5e10-af94-578d2aca0872'::uuid, 'Angola'),  -- C.R.D. Libolo
    ('74f87882-fcec-537a-9494-45898cd86a2f'::uuid, 'Argentina'),  -- 9 de Julio Rafaela
    ('e6acda7f-eb77-5c4e-82c4-440bda218348'::uuid, 'Argentina'),  -- Acassuso
    ('76e00772-4939-5fd6-baa2-3d9eea18853d'::uuid, 'Argentina'),  -- Argentinos Juniors
    ('234e8b1c-68eb-5e9e-90ac-ef45e9ec0465'::uuid, 'Argentina'),  -- Atlético Rafaela
    ('d45d32c0-7ca7-5437-8a53-25bc47bb800c'::uuid, 'Argentina'),  -- Belgrano W
    ('4dfd14f6-3969-5c4f-bc4a-29865a514b17'::uuid, 'Argentina'),  -- Berazategui
    ('a1434d07-71f1-5721-8a58-3b4621947270'::uuid, 'Argentina'),  -- Boca Juniors W
    ('df1b651b-43d6-5f1c-b847-d99754313cfc'::uuid, 'Argentina'),  -- Brown de Adrogué
    ('a1937a83-1cf7-5c4d-9458-bb83247325e2'::uuid, 'Argentina'),  -- CA Bartolome Mitre
    ('83c8d484-3d5f-509e-8b16-cb1f76f57109'::uuid, 'Argentina'),  -- CA Chaco For Ever
    ('f6186f11-ab27-5421-b67a-b7683c7bba8f'::uuid, 'Argentina'),  -- CA Defensores de Belgrano
    ('91d89501-53b9-54f7-839c-c8a4af225970'::uuid, 'Argentina'),  -- CA San Miguel
    ('3801ef70-bb4f-5e72-a891-2a6368234cc7'::uuid, 'Argentina'),  -- CASD Camioneros
    ('b6e019aa-dd42-544d-90b9-557f6c600897'::uuid, 'Argentina'),  -- CD UAI Urquiza
    ('b95850ce-47ab-52be-8bca-ce895c463463'::uuid, 'Argentina'),  -- CS Deportivo Liniers
    ('95761278-9e1a-56c7-93ca-2aae2e8c3264'::uuid, 'Argentina'),  -- Central Córdoba de Santiago
    ('3623866c-7aac-57ae-a137-23ebe6dd4378'::uuid, 'Argentina'),  -- Club Atlético Mitre
    ('fd6bb0bc-0cac-52d5-8df0-92378dc2a946'::uuid, 'Argentina'),  -- Costa Brava
    ('d9af133e-a27a-5372-bf05-52dc9862a221'::uuid, 'Argentina'),  -- Defensores de Belgrano de Villa Ramallo
    ('e6a61624-6015-5c01-8aea-96b987ca2265'::uuid, 'Argentina'),  -- Defensores de Vilelas
    ('39533c69-6173-59e7-9876-1e29fa93f424'::uuid, 'Argentina'),  -- Deportivo Merlo
    ('78be22ec-8f7e-5b40-b837-8091ad5e320a'::uuid, 'Argentina'),  -- Deportivo Rincón
    ('9dd5dcd6-6e61-5a7f-a47e-5091cf6e549c'::uuid, 'Argentina'),  -- El Linqueno
    ('65c82c7d-9ba5-55d1-b9fd-513cfd4eba9f'::uuid, 'Argentina'),  -- Estrella Del Sur
    ('7ea71837-4ac6-5fa4-84df-9b3a3602eaee'::uuid, 'Argentina'),  -- Fundacion Amigos
    ('7dacb68c-c347-5da4-93ee-8bba63a6005d'::uuid, 'Argentina'),  -- Huracán Las Heras
    ('c5b598d3-392b-5d5b-8899-d0317da991ad'::uuid, 'Argentina'),  -- Ituzaingó
    ('ac0b7682-b9df-56c2-afb3-bcd5bff3dc6f'::uuid, 'Argentina'),  -- Juventud Unida Universitario
    ('4899510f-1598-5618-9971-c82370fcff2e'::uuid, 'Argentina'),  -- Laferrere
    ('b6411c9b-2f0b-59f3-9cba-1d222fc10a75'::uuid, 'Argentina'),  -- Lanus W
    ('4202ca90-2e31-5863-a035-d6ac1dccb79c'::uuid, 'Argentina'),  -- Olimpo
    ('8fe8080f-e93d-574d-b698-f8fdf6d1385f'::uuid, 'Argentina'),  -- Patronato de Parana
    ('965aa57b-4bf8-5aa3-bf87-1a245dcc6a12'::uuid, 'Argentina'),  -- Racing Club 2
    ('1eb3bad6-c67e-5db7-871f-a60f0432eb49'::uuid, 'Argentina'),  -- Racing Club W
    ('ec8b6120-01e0-5e7a-b83b-7ae68b4fe3de'::uuid, 'Argentina'),  -- Racing de Córdoba
    ('7c9161dc-515d-5cd8-b3e3-94f722462dc4'::uuid, 'Argentina'),  -- River Plate 2
    ('024b7814-17bc-54d0-af7c-0af1a27f6370'::uuid, 'Argentina'),  -- River Plate W
    ('d013cc9d-a5a5-5810-8036-9ae0897be9dc'::uuid, 'Argentina'),  -- San Lorenzo W
    ('0251be0a-34d6-54d8-b64c-9051f08fc4a8'::uuid, 'Argentina'),  -- San Luis W
    ('730fa1d6-3bc9-5a41-8ddd-99d17512e4e6'::uuid, 'Argentina'),  -- San Martín Mendoza
    ('2cc14fe7-6ef3-5727-ab1f-bc7e854f88aa'::uuid, 'Argentina'),  -- San Martín de Formosa
    ('0a21bde9-7fee-5b1a-a2e5-3f1770cafb30'::uuid, 'Argentina'),  -- Sportivo Atenas
    ('d0c77ae2-dbed-5155-9f4f-3b6e35f8abfd'::uuid, 'Argentina'),  -- Sportivo Belgrano
    ('c540b8c1-ae4a-5a43-a256-764d2c89dc86'::uuid, 'Argentina'),  -- Sportivo Las Parejas
    ('6ae0d7ee-e38c-5027-854b-348c02f79968'::uuid, 'Argentina'),  -- Talleres Cordoba 2
    ('f615b6a3-41a3-5424-90f6-519a31f1f48f'::uuid, 'Argentina'),  -- Talleres Cordoba W
    ('28215e78-2df4-552a-bc42-2777150d68d9'::uuid, 'Argentina'),  -- Villa Mitre
    ('3547895e-cb2f-5ec7-a5e8-360360d7fd66'::uuid, 'Armenia'),  -- Andranik
    ('f31ea074-8fa2-5d30-9d44-3c152cfccfb4'::uuid, 'Armenia'),  -- Ararat Yerevan 2
    ('084139db-9da8-5964-b9c3-8cec3a77f2bb'::uuid, 'Armenia'),  -- Ararat-Armenia 2
    ('11e2fb8a-3e2c-5258-b2af-71457b98fd7b'::uuid, 'Armenia'),  -- Avshar Ararat
    ('365f35b5-bf28-58c0-911e-e9fefc784dac'::uuid, 'Armenia'),  -- BKMA 2
    ('45492e46-c1c8-5d73-80ee-ae82adc23484'::uuid, 'Armenia'),  -- Bentonit
    ('6aaba00d-f363-5f06-86c7-4cae66faad63'::uuid, 'Armenia'),  -- Lernayin A.
    ('9cb58fbe-303e-5f94-be8a-8ef7d81dd14c'::uuid, 'Armenia'),  -- Lernayin Artsakh
    ('08ced837-eea9-57fb-8e67-43cf02234d89'::uuid, 'Armenia'),  -- Lori
    ('5002fdda-d54c-503e-bf75-b559c2e8064d'::uuid, 'Armenia'),  -- Mika
    ('30e5a99b-df3e-5b43-bedd-b680cff76091'::uuid, 'Armenia'),  -- Noah 2
    ('3e6e9280-1b3d-5453-9524-2b84f3917347'::uuid, 'Armenia'),  -- Noravank
    ('9ee2679b-30a7-595e-bba6-3dc2c4af673a'::uuid, 'Armenia'),  -- Olympia Yerevan
    ('debc3047-c7fb-5222-b8e1-4845b82d5766'::uuid, 'Armenia'),  -- Pyunik Yerevan 2
    ('716b6741-165f-56c4-911c-ad825153e9c1'::uuid, 'Armenia'),  -- Sardarapat 2
    ('5b7847c8-39dc-52b1-9d57-f7a7f4e0d605'::uuid, 'Armenia'),  -- Sevan
    ('e026c61e-ff67-5c8f-93c6-088da96e286c'::uuid, 'Armenia'),  -- Shirak Gyumri 2
    ('80ff621a-886c-52a7-aeaa-44f6cbb3a91e'::uuid, 'Armenia'),  -- Urartu 2
    ('9f83fd20-bfec-533e-abbd-ba3f72b9a349'::uuid, 'Australia'),  -- Adelaide Croatia Raiders
    ('25344116-098b-5533-8d0a-7d2bf6160364'::uuid, 'Australia'),  -- Adelaide Olympic
    ('5d172b16-7755-5e13-aafe-751e3f735f74'::uuid, 'Australia'),  -- Blacktown City FC
    ('49cb0e48-b3b4-5ef3-a50d-3f69a6627805'::uuid, 'Australia'),  -- Brunswick Juventus FC
    ('f403b38a-1a04-57f9-96dd-23016adeb7e6'::uuid, 'Australia'),  -- Casuarina
    ('35a946b1-9b7d-54df-b44d-980ae899ecdf'::uuid, 'Australia'),  -- Cooks Hill United FC
    ('debaeff6-60b8-5f80-a5c1-b6838d02ab10'::uuid, 'Australia'),  -- Cumberland United
    ('ac85a2bf-d38b-536b-84d9-33d9ec76e3cd'::uuid, 'Australia'),  -- Darwin Hearts FC
    ('c2bcb4e7-9036-529b-9752-fd803d7eed92'::uuid, 'Australia'),  -- Darwin Olympic
    ('4d7fc90d-678c-50ce-94e4-b9e75f279634'::uuid, 'Australia'),  -- Edge Hill United
    ('7393d0b0-098d-5c36-beef-93c2892d3a18'::uuid, 'Australia'),  -- FK Beograd
    ('b309caae-f305-59e2-849b-33af8d58e8d4'::uuid, 'Australia'),  -- Fremantle City FC
    ('d912b0e1-d6c4-58a0-bd4f-3b9f99da8094'::uuid, 'Australia'),  -- Glenorchy Knights
    ('2922db16-0f8d-5c6e-934a-45f7db139e54'::uuid, 'Australia'),  -- Hume City FC
    ('7e043560-6816-5da5-b7b3-2ea0713213c1'::uuid, 'Australia'),  -- Kingborough Lions
    ('9bf9fe3a-1571-5657-8b4e-bdba5f20f1ea'::uuid, 'Australia'),  -- Lambton Jaffas FC
    ('3ff1403c-a327-5474-9338-b8047d0ee945'::uuid, 'Australia'),  -- Maitland
    ('df7d409b-fab1-510f-8545-8bd85177c5d7'::uuid, 'Australia'),  -- Marlin Coast Rangers
    ('fdfc3b4e-fd47-5e52-bcb2-ba828efe02cc'::uuid, 'Australia'),  -- Melbourne Srbija
    ('79ff4ed7-615b-5bee-b1af-f6e781be9e53'::uuid, 'Australia'),  -- North Sunshine Eagles SC
    ('249e3915-4a9a-5faf-87e5-713f45e62e31'::uuid, 'Australia'),  -- Northern Tigers
    ('03e1987f-31b7-5802-9a8a-3e617b8373ff'::uuid, 'Australia'),  -- Nunawading City FC
    ('4e972de2-6e04-5d64-90db-28666c35b816'::uuid, 'Australia'),  -- O'Connor Knights
    ('946fd9d6-5e84-56c3-bfc9-d61a49212489'::uuid, 'Australia'),  -- Olympic FC
    ('afaa62ed-b85d-5ef8-a2d3-87023ff105f9'::uuid, 'Australia'),  -- Olympic Kingsway
    ('d9b7a0f4-8105-5c91-850a-5d3cc9a5c715'::uuid, 'Australia'),  -- Perth RedStar FC
    ('b3d902d8-27cb-5044-861b-dfcdaef5a96d'::uuid, 'Australia'),  -- Port Melbourne Sharks SC
    ('a4c0b9a0-9275-5702-83d4-62f9939e87d2'::uuid, 'Australia'),  -- Rochedale Rovers
    ('a418ad14-573c-524a-aa08-c6c855571efa'::uuid, 'Australia'),  -- Rockdale Ilinden
    ('315aa33f-cf56-5c7f-8808-410265fa2770'::uuid, 'Australia'),  -- SD Raiders FC
    ('75df6c55-9e60-562e-8094-192aa6bab56a'::uuid, 'Australia'),  -- Stirling Macedonia FC
    ('62439d18-7bce-502d-985e-bde64571c37a'::uuid, 'Australia'),  -- Tigers FC
    ('a0a29a08-80b3-5131-9f21-3a2158778749'::uuid, 'Australia'),  -- University Azzurri FC
    ('b7183258-179e-5f69-aa20-66e71f670a84'::uuid, 'Australia'),  -- Western Sydney Wanderers FC
    ('875a35b0-a10f-557e-bec2-2f4570e51b61'::uuid, 'Australia'),  -- Weston Bears
    ('6b10a98c-e109-5776-9065-f990862bea90'::uuid, 'Austria'),  -- A XIII-Auhof Center
    ('efdcbbd8-a3f3-50c1-85cd-894aee4ae9fd'::uuid, 'Austria'),  -- Altach
    ('2f3775f3-fdf0-5074-a78e-2248f61b94c0'::uuid, 'Austria'),  -- Austria Lustenau
    ('583bd5d4-876f-5e39-8b27-22fac39abe0e'::uuid, 'Austria'),  -- Austria Wien II
    ('db4c634d-b2b0-5aff-97a2-5c8653cabdef'::uuid, 'Austria'),  -- Deutschlandsberger SC
    ('65dc49d6-2d92-5092-97ae-af60141f9389'::uuid, 'Austria'),  -- FCM Traiskirchen
    ('3193bed8-a8f2-59d7-aafb-f5e87649d747'::uuid, 'Austria'),  -- First Vienna (Am)
    ('2e7a318d-0814-5d9e-a647-41ec069168b0'::uuid, 'Austria'),  -- Hartberg
    ('acc6df55-432f-5725-8183-ab345aefae3d'::uuid, 'Austria'),  -- LASK
    ('34076d1f-7485-58f9-942f-30406d5bcb7e'::uuid, 'Austria'),  -- Lac Inter
    ('2413fec7-bce5-5130-a351-88bb0b314240'::uuid, 'Austria'),  -- Leithaprodersdorf
    ('201bb7fe-2c32-53e6-9f41-b9c8a75e5f94'::uuid, 'Austria'),  -- Rapid Wien
    ('df574904-10c1-5d54-966d-33682e0c5265'::uuid, 'Austria'),  -- Red Star-Penzing
    ('69cbacf9-abb0-5230-baf4-9e5f8ab8df9c'::uuid, 'Austria'),  -- SK Austria Klagenfurt
    ('88392eea-dc39-56f3-a798-077a6a4fea60'::uuid, 'Austria'),  -- SV Lafnitz
    ('817aa143-4af0-5c0c-8b97-830b8f5577cd'::uuid, 'Austria'),  -- Schwechat
    ('8f7ad139-88c1-5be8-bc1e-7d0cce50e9dc'::uuid, 'Austria'),  -- Simmeringer
    ('fbb6ce00-beca-5c51-8d8f-598cddeaa1b3'::uuid, 'Austria'),  -- Stammersdorf
    ('4fa140f9-d143-5079-8f2c-8c5e61f112ec'::uuid, 'Austria'),  -- TWL Elektra
    ('90c313dd-9c5e-5a55-9238-eb270eae26f5'::uuid, 'Austria'),  -- Wolfsberger AC
    ('aaadfcb1-994c-5d7b-91ae-6081dbf63bde'::uuid, 'Azerbaijan'),  -- Gancabasar
    ('cc5ad794-55ee-591a-a1ac-cb438f5199a5'::uuid, 'Bahrain'),  -- Al Budaiya
    ('3910e45b-d038-55af-957b-e5ac8621a52a'::uuid, 'Bahrain'),  -- Al Hala
    ('316974b8-4e95-501d-86cc-335acdc67c11'::uuid, 'Bahrain'),  -- Al Shabbab
    ('c26c7995-17dd-55b0-8281-305aa92b1a75'::uuid, 'Bahrain'),  -- Bahrain SC
    ('6a4ad892-a2aa-523d-936a-cec9806fb55d'::uuid, 'Bangladesh'),  -- Azampur Uttara
    ('0269de78-bbf0-596e-a624-4fb6e1a97145'::uuid, 'Bangladesh'),  -- Chittagong Abahani
    ('8c0b6048-7b9e-5f4c-a709-1fdaf7c3e4d3'::uuid, 'Bangladesh'),  -- Muktijoddha Sangsad
    ('16630fd2-bd51-571c-aa8c-68cd94fd71c2'::uuid, 'Belgium'),  -- Anderlecht Futures
    ('3c6b8ae1-c7df-5d3d-ba7e-ebf68e9cf138'::uuid, 'Belgium'),  -- Anderlecht Futures
    ('6cb47d44-8548-5cd3-a87d-1138fed64ca3'::uuid, 'Belgium'),  -- Anderlecht U23
    ('2a6b1228-5100-5adf-812f-187d23ad441c'::uuid, 'Belgium'),  -- Beerschot
    ('e2ac730e-c584-55e0-94cc-3d52daaf2d15'::uuid, 'Belgium'),  -- Beerschot
    ('a23212e1-4536-51fb-bc83-c9127420d05b'::uuid, 'Belgium'),  -- Beveren U21
    ('821e203b-1062-5117-b085-445867566ddb'::uuid, 'Belgium'),  -- Cercle Brugge KSV 2
    ('37bd4d3f-6115-5511-94da-186b6ee02c67'::uuid, 'Belgium'),  -- Club Brugge II W
    ('3b504efa-6c3f-5503-9927-3eb0cfdbf2af'::uuid, 'Belgium'),  -- Club Brugge KV U23
    ('a8c861f2-1b04-5ae1-b5ee-093741a0ba0d'::uuid, 'Belgium'),  -- Club Brugge NXT
    ('dbbe345f-c8e9-54aa-8347-385ec382d9dd'::uuid, 'Belgium'),  -- Club Brugge NXT
    ('113945cc-464d-57b6-910f-732e8159cf35'::uuid, 'Belgium'),  -- Club Brugge W
    ('2dd26f0b-8d29-59f3-90c8-bc6223246b6f'::uuid, 'Belgium'),  -- Eupen
    ('d114c443-7d31-5e75-b489-189edb6e609e'::uuid, 'Belgium'),  -- Eupen
    ('715c53b6-05bf-573a-a581-bca4d9dfb998'::uuid, 'Belgium'),  -- Eupen 2
    ('4a52932f-a5ef-57ad-8ca7-9e5bfd12675e'::uuid, 'Belgium'),  -- FC Liège
    ('e717a2b2-b790-5058-86a9-2c115367177a'::uuid, 'Belgium'),  -- FC Liège
    ('377cf88b-1af0-5c66-9e66-bea213333a80'::uuid, 'Belgium'),  -- FCV Dender EH
    ('579263d8-c697-59bb-b2f7-1de79fdd4efb'::uuid, 'Belgium'),  -- FCV Dender EH
    ('1ba3b3df-6461-5e0e-ae5d-28075d7cabee'::uuid, 'Belgium'),  -- Famkes Oostende W
    ('5d1918a0-781c-5582-85ec-50b73b30f5a6'::uuid, 'Belgium'),  -- Femina Woluwe W
    ('4567cb87-bd70-5701-980b-0768e1b72e4d'::uuid, 'Belgium'),  -- Flenu
    ('00e1c714-e292-5616-99d6-af6c53f9293b'::uuid, 'Belgium'),  -- Francs Borains
    ('5d0bc045-2d8b-5ccf-ba70-36a0886b2426'::uuid, 'Belgium'),  -- Francs Borains
    ('dba31160-07a5-5ba4-ba4a-85935e02100b'::uuid, 'Belgium'),  -- Francs Borains
    ('2a52c247-a2ac-528c-9cbe-fd2314c6303a'::uuid, 'Belgium'),  -- Genk II W
    ('32f66230-4977-514c-ac42-2e7ec739e0d9'::uuid, 'Belgium'),  -- Genk U23
    ('352bc83e-011c-5368-93db-46d283ff6cdc'::uuid, 'Belgium'),  -- Genk U23
    ('6a77eb13-ff0d-58eb-b64e-4c9e79c4a5b6'::uuid, 'Belgium'),  -- Genk U23
    ('69b93560-6f48-5a63-9750-71af1ed69bba'::uuid, 'Belgium'),  -- Genk W
    ('0d38d70a-14b3-5d66-ba8d-7a84200b9046'::uuid, 'Belgium'),  -- Gent U23
    ('485da488-cdc4-516a-af76-94bb2e49915a'::uuid, 'Belgium'),  -- Gent U23
    ('b1e58731-dc7e-5dde-8c34-5d4e27498083'::uuid, 'Belgium'),  -- Gent U23
    ('77924179-5e49-54d7-89b8-b56183def075'::uuid, 'Belgium'),  -- Gent W
    ('a133d765-75f3-5909-b86e-ff3e58d26360'::uuid, 'Belgium'),  -- Habay La Neuve
    ('ba826654-6459-5c9f-a4cf-4f3555d0f68e'::uuid, 'Belgium'),  -- Hasselt
    ('f3920a2b-671b-5b4b-8c1f-a593f8ba3b9c'::uuid, 'Belgium'),  -- Herent W
    ('ceef652c-ae17-5161-8884-38ac4ebe31b8'::uuid, 'Belgium'),  -- Herk Sport Hasselt W
    ('e03cd571-58af-5468-9f23-aee05208c178'::uuid, 'Belgium'),  -- K. Lierse S.K.
    ('03c5a7e9-1a64-591c-b5d3-8a67a505554b'::uuid, 'Belgium'),  -- K. Lierse SK
    ('c08a7288-f588-5850-9330-146e580f9692'::uuid, 'Belgium'),  -- K. Lierse SK
    ('cc49ea80-4a82-5932-bd3c-9e68b8bb77c6'::uuid, 'Belgium'),  -- KFC Damme W
    ('8452093a-9de6-5da7-8c15-39c54552dd30'::uuid, 'Belgium'),  -- KFC Nijlen
    ('cb662673-2957-5fd5-a9e2-b6c0dec029f6'::uuid, 'Belgium'),  -- KSC Lokeren
    ('df9d4441-261f-5885-9594-09d469ba30ec'::uuid, 'Belgium'),  -- KSC Lokeren
    ('2ad84b15-e41d-5ca0-bd92-5a08c0dc92c3'::uuid, 'Belgium'),  -- KSK Heist
    ('b4dff02f-578d-5e0a-9d4b-a5ff86f52baa'::uuid, 'Belgium'),  -- KV Mechelen 2
    ('b42cdead-4267-5835-ac6d-a6a3d50014d1'::uuid, 'Belgium'),  -- Kortrijk U21
    ('100a749b-649b-5f6e-b8b8-95ed5112d00e'::uuid, 'Belgium'),  -- Leuven II W
    ('81876595-938a-5fa5-9a9a-015a1170278d'::uuid, 'Belgium'),  -- Londerzeel
    ('e57555ec-6a8e-5fa0-bc50-0d5434417c15'::uuid, 'Belgium'),  -- Mechelen W
    ('1f2f1358-fe7e-553d-a260-51d2e560c7f6'::uuid, 'Belgium'),  -- Mons W
    ('16aeea56-7adb-5b8b-baec-12c6c59bb882'::uuid, 'Belgium'),  -- OC Charleroi
    ('bfb1bf0f-265d-56ce-9bc4-eb0cf2cb9c67'::uuid, 'Belgium'),  -- Olsa Brakel W
    ('2fdab6cd-d3f1-5746-ad01-18644b3c38f6'::uuid, 'Belgium'),  -- Patro Eisden
    ('5d3ca230-d7d5-5845-a9e7-fd8d8ea9bb4a'::uuid, 'Belgium'),  -- Patro Eisden
    ('83d40c41-39f8-59db-940a-1adbaa9f16d1'::uuid, 'Belgium'),  -- Patro Eisden
    ('97c4d387-3e0a-556c-87cc-e2f8f3385905'::uuid, 'Belgium'),  -- RAAL La Louviere W
    ('0786d49f-ef0b-5e50-91d9-c9be0f4ff7c7'::uuid, 'Belgium'),  -- RFC Liege
    ('8ddade46-a348-566f-9b58-63af035537a4'::uuid, 'Belgium'),  -- RFC Seraing
    ('ce974f0a-b053-5c9f-9bf9-76c1d4edb104'::uuid, 'Belgium'),  -- RFC Seraing
    ('fcb1af2a-e9cb-58fc-abd8-9910cf40c207'::uuid, 'Belgium'),  -- RSC Anderlecht II W
    ('24ab1d5e-352c-5e27-9a92-47c8b0783db8'::uuid, 'Belgium'),  -- RSC Anderlecht W
    ('0c61a70e-d4f8-5934-95bb-694fa3d78338'::uuid, 'Belgium'),  -- Renaissance Mons
    ('188d8663-6be4-55f7-82b6-7fcf9ddd2d45'::uuid, 'Belgium'),  -- Royal Union SG 2
    ('c637e724-5911-59df-a3ba-009f637ed3ee'::uuid, 'Belgium'),  -- Schoonbeek-Beverst W
    ('8ecbf998-5b39-555e-9074-8414d5dd25ca'::uuid, 'Belgium'),  -- Sp. Hasselt W
    ('051151fe-a74d-5fb3-bffc-1d73657117d9'::uuid, 'Belgium'),  -- Sporting Hasselt
    ('e2193d0f-ecda-599d-812c-d23f5ae40958'::uuid, 'Belgium'),  -- Sporting Hasselt
    ('969c741c-116e-588c-bc28-443fcf264fa7'::uuid, 'Belgium'),  -- Sporting Lokeren
    ('477ee401-a201-5e45-bb5b-1cf485942c76'::uuid, 'Belgium'),  -- St. Liege II W
    ('8dd7f4e1-2273-5dae-abaf-dd75f17e6baa'::uuid, 'Belgium'),  -- St. Liege U23
    ('b5b8165a-982e-5edf-83bd-3670eb167562'::uuid, 'Belgium'),  -- St. Liege W
    ('daec9233-2c0c-57da-a92f-6ff5be59e9a9'::uuid, 'Belgium'),  -- St. Truiden 2
    ('c004e264-c2d2-538e-8d1e-227b958b8bef'::uuid, 'Belgium'),  -- Stade Mouscronnois W
    ('39a529c0-c97c-51aa-8fbf-0c5008f9b47b'::uuid, 'Belgium'),  -- Union Rochefortoise
    ('0121a03a-1d9e-5b90-89a2-707908cb56dc'::uuid, 'Belgium'),  -- Virton
    ('0f8d8496-4bec-5186-9bb3-26540424ff3f'::uuid, 'Belgium'),  -- Virton
    ('d56137fc-7480-5113-80db-a1612d7894cd'::uuid, 'Belgium'),  -- Virton
    ('0148a49a-55ef-5520-a80e-8fe94107f508'::uuid, 'Belgium'),  -- Waregem 2
    ('a90ea059-c328-5f95-8024-5461bef394d3'::uuid, 'Belgium'),  -- Waregem 2 W
    ('0165430a-1f73-5d88-b19c-d01bf8b3dcd4'::uuid, 'Belgium'),  -- Waregem W
    ('fb0f7fb0-d403-5c59-b343-0d121924fb96'::uuid, 'Belgium'),  -- Westerlo W
    ('484e4b63-36d8-59c8-bf27-32f178b30cd2'::uuid, 'Bermuda'),  -- Dandy Town Hornets
    ('6113b021-4042-5c44-86df-3ada2d5fc289'::uuid, 'Bermuda'),  -- Devonshire Colts
    ('b91d73ac-dfc6-5f14-af4e-0ae4bcc37310'::uuid, 'Bermuda'),  -- Devonshire Cougars
    ('7d3fe588-f5dd-5ade-a0ff-3f18d3e351d9'::uuid, 'Bermuda'),  -- North Village Rams
    ('5b5ca812-4ec5-52ef-84cb-f83b14379b97'::uuid, 'Bermuda'),  -- PHC Zebras
    ('8967cac7-34c4-58f1-ad26-938dd94a7a27'::uuid, 'Bermuda'),  -- Paget
    ('61b8ac21-18aa-53bc-a3c7-0411437ad0af'::uuid, 'Bermuda'),  -- Somerset
    ('8fbb6198-e3e5-58a3-9f8b-84cb5a07d7ff'::uuid, 'Bermuda'),  -- St. Georges Colts
    ('95c9b607-6cb0-5391-b1d1-947d64da437f'::uuid, 'Bermuda'),  -- X-Roads Warriors
    ('e404753c-b631-532b-9fb0-18fc3b467135'::uuid, 'Bermuda'),  -- YMSC
    ('4840077b-b90b-50b2-ae01-ab8e9cea89e9'::uuid, 'Brazil'),  -- A. Acreano W
    ('1d7f5077-43f2-58e7-aa83-a2e43454d43a'::uuid, 'Brazil'),  -- AD Boquinhense
    ('cfed3990-7264-5dcf-8f10-645f7ffd4692'::uuid, 'Brazil'),  -- AJAP W
    ('49934c73-9d78-5769-bd93-56e7d7e51384'::uuid, 'Brazil'),  -- Acao U20 W
    ('c16b7093-1075-5391-94b3-3cb9547886cc'::uuid, 'Brazil'),  -- Amadense
    ('d15bf664-4481-5426-a67a-081fc5ac8101'::uuid, 'Brazil'),  -- America EC W
    ('d1d60584-0378-500b-adb3-175f860e9b28'::uuid, 'Brazil'),  -- América-MG
    ('5eaa6cf5-3295-5b86-b1f4-b28a50fbc691'::uuid, 'Brazil'),  -- Assermurb W
    ('40021dc9-020f-567a-bb65-42c124184e50'::uuid, 'Brazil'),  -- Athletico Paranaense
    ('68747698-4ee2-5a61-9643-ecd9043ad9ad'::uuid, 'Brazil'),  -- Athletico-PR
    ('8a9d6c3b-51d4-56f0-ad18-4ef37910cd58'::uuid, 'Brazil'),  -- Atletico Central
    ('20a1200d-d035-5dde-b4f2-e70e84dd1faa'::uuid, 'Brazil'),  -- Atletico Central W
    ('2402a829-ae10-5145-a100-6f4e9859d368'::uuid, 'Brazil'),  -- Atletico-MG U20 W
    ('8366968a-a09e-59ac-9f30-554dcaf18985'::uuid, 'Brazil'),  -- Atlético-GO
    ('303b5a6a-4efb-542e-b809-884b893420f8'::uuid, 'Brazil'),  -- Botafogo ASF
    ('f43d3f94-6f97-5ee2-a82e-6f177fcb7082'::uuid, 'Brazil'),  -- Botafogo U20 W
    ('aa23c7fd-1623-52cc-b2cf-fe2d49992abb'::uuid, 'Brazil'),  -- Bragantino W
    ('8fa57c87-ddf4-5540-891a-66e5f2bdd708'::uuid, 'Brazil'),  -- CRB W
    ('7d1fe2af-efab-5090-8236-05dab9cb50c2'::uuid, 'Brazil'),  -- Centro Olimpico U20 W
    ('438a1ff2-2913-5247-b4ff-29650e041704'::uuid, 'Brazil'),  -- Comercial de Pirangi W
    ('3f108e83-0109-5d2e-b70e-a2a228e483f4'::uuid, 'Brazil'),  -- Corinthians U20
    ('98b92b91-b99b-5024-9266-e2ba37aacd30'::uuid, 'Brazil'),  -- Corinthians U20 W
    ('094ac6ed-e3b9-5d0d-ba83-4a55abd6c3b1'::uuid, 'Brazil'),  -- Corinthians W
    ('7094e93d-5c90-5cc9-ad2c-314ef022f0a9'::uuid, 'Brazil'),  -- Coritiba SE
    ('ab0bb2c1-012b-5679-96a3-e894a4bf7dbc'::uuid, 'Brazil'),  -- Criciuma W
    ('226d5a63-04e2-5918-bb58-bfd471de68c2'::uuid, 'Brazil'),  -- Dendele
    ('8f984f07-72a5-539c-984e-fb40074762e1'::uuid, 'Brazil'),  -- Estrela Potiguar W
    ('9efb54e0-b63b-5bdf-a12f-4045e549edcb'::uuid, 'Brazil'),  -- Falcon W
    ('a62c5710-69e4-5aea-969a-a84886a25b95'::uuid, 'Brazil'),  -- Ferroviaria U20 W
    ('ec354a7a-7e9c-5a0d-9640-d44f64829433'::uuid, 'Brazil'),  -- Ferroviaria W
    ('f318edd8-1868-587f-8bff-2803223b3600'::uuid, 'Brazil'),  -- Flamengo RJ U20 W
    ('593c9a74-a4f0-5356-a457-4d5eadc29288'::uuid, 'Brazil'),  -- Fluminense U20 W
    ('34e08733-87a8-56e0-9085-39a1254f219a'::uuid, 'Brazil'),  -- Forca Jovem Aquidaba
    ('4dbe9576-cab5-55e0-a47e-13a6b735791b'::uuid, 'Brazil'),  -- Forca Jovem Aquidaba W
    ('c4c7dc54-4f27-53c9-b8f3-fcb956726a7b'::uuid, 'Brazil'),  -- Galvez W
    ('49b0a295-d1f2-5453-9a1d-5e6caf8077b7'::uuid, 'Brazil'),  -- Globo W
    ('96b55cc0-2512-5244-9052-59debfb069f7'::uuid, 'Brazil'),  -- Goiatuba
    ('3fdc7ba8-7414-5bb3-9953-5e0a229f6c01'::uuid, 'Brazil'),  -- Gramore W
    ('39d7b8f6-b20f-54ee-a0f2-5dfe3cc1ec1d'::uuid, 'Brazil'),  -- Gremio
    ('302a0aa3-22ff-50d4-901a-ae1de5b2c520'::uuid, 'Brazil'),  -- Gremio W
    ('d316c103-c432-5050-ba76-700679a5ab8a'::uuid, 'Brazil'),  -- Grêmio Prudente
    ('e9e8b184-c37f-54f6-a66f-2bb823224fcb'::uuid, 'Brazil'),  -- Guarani de Paripueira W
    ('aaef1782-62d9-5987-8b0b-7cf7d5bde9ad'::uuid, 'Brazil'),  -- Ind. Atalaia W
    ('53d27f03-7ab9-5751-b4fa-d1566ef748ed'::uuid, 'Brazil'),  -- Internacional U20 W
    ('b8c2d5ee-ebec-5aac-8235-108d25dd4100'::uuid, 'Brazil'),  -- Internacional W
    ('a0419e22-cae1-5321-b8a0-387b71ce46ab'::uuid, 'Brazil'),  -- Ipojuca W
    ('a6d14391-eb5b-5676-b1ee-9daaf37ed461'::uuid, 'Brazil'),  -- Juventude W
    ('7b185afd-9957-5b1a-af4e-93141db5a9b5'::uuid, 'Brazil'),  -- Lagarto W
    ('1b278c16-3255-5636-955e-58925af8eaad'::uuid, 'Brazil'),  -- Marata
    ('f1fdc5d8-be0c-5b6d-b4b9-86b487a72113'::uuid, 'Brazil'),  -- Marata W
    ('b6eb1353-3081-5707-9ee9-25ff8b10d572'::uuid, 'Brazil'),  -- Mocidade
    ('fe1df9ea-1a3d-5aa4-8ab2-96736af11fb2'::uuid, 'Brazil'),  -- Monamy W
    ('55c19a41-5fce-532e-9cb1-2d790630ddea'::uuid, 'Brazil'),  -- Nauas EC W
    ('da37e645-e367-544d-b39a-1101e7b68226'::uuid, 'Brazil'),  -- Noroeste
    ('3565f97b-b562-589b-b58f-ebb3f0b3598b'::uuid, 'Brazil'),  -- Palmeiras
    ('298d59f5-3894-5e22-afce-cc9cce11f6cc'::uuid, 'Brazil'),  -- Palmeiras U20 W
    ('8b6c7985-3f5d-53cf-8d5e-fa4e006ecced'::uuid, 'Brazil'),  -- Palmeiras W
    ('f6a662d4-7733-542b-8930-6627eea97219'::uuid, 'Brazil'),  -- Podpah Funkbol Clube
    ('762e03b6-d50c-5856-a4fc-e0327d817cbc'::uuid, 'Brazil'),  -- Potiguar de Mossoró W
    ('2984de5b-77f6-5cb8-a639-7c1d92ec6470'::uuid, 'Brazil'),  -- Potyguar Seridoense W
    ('6b94497c-8042-50ae-987b-3dd438ccd412'::uuid, 'Brazil'),  -- Propria
    ('d8061fcf-e999-599f-b153-6438027efa50'::uuid, 'Brazil'),  -- RB Bragantino U20 W
    ('82fb148b-f623-55be-919d-9ea39c602d48'::uuid, 'Brazil'),  -- Realidade Jovem W
    ('89f587f7-54e1-5635-8b0b-e2632e5496f4'::uuid, 'Brazil'),  -- Riachao
    ('c064b2f2-c859-56ad-9c72-4a80c144752d'::uuid, 'Brazil'),  -- Santa Cruz SE
    ('5de9b1f0-7940-5721-b573-310025ff3bb8'::uuid, 'Brazil'),  -- Santos U20 W
    ('7c4ba94f-f375-55bc-87ef-5f4c89d0a6c1'::uuid, 'Brazil'),  -- Santos W
    ('b140d120-e1a7-5e6e-b937-06f725f199a1'::uuid, 'Brazil'),  -- Sao Paulo
    ('1bc3164e-a1fe-5142-93a4-f4544145283e'::uuid, 'Brazil'),  -- Sao Paulo U20 W
    ('0f791c6b-8b61-5046-88b7-16d8d35bb799'::uuid, 'Brazil'),  -- Sao Paulo W
    ('c25ca6fe-bbda-5032-816a-d71538dcb5d5'::uuid, 'Brazil'),  -- Serra Branca
    ('802cfee9-78fa-57bb-9891-353bedc60fd7'::uuid, 'Brazil'),  -- Serrano FC
    ('084f9f2f-915f-56e4-aea9-6dbe9cdaa625'::uuid, 'Brazil'),  -- Sete de Junho
    ('f5964aa9-845e-5551-a01f-f2788b1c5a3b'::uuid, 'Brazil'),  -- Socorro W
    ('93014c3d-dd9f-51b9-8901-8be867aa7100'::uuid, 'Brazil'),  -- Sport Recife U20 W
    ('84c7a81a-5868-5589-a13a-37f4bf3f7810'::uuid, 'Brazil'),  -- Sport Recife W
    ('9ff9afb6-86ff-5308-b641-7a378b25829a'::uuid, 'Brazil'),  -- São José-RS
    ('0409cbf3-024a-5445-9700-9713f922fb5f'::uuid, 'Brazil'),  -- São José-SP
    ('eefca546-c332-59fa-b987-433cd0563515'::uuid, 'Brazil'),  -- Taubate W
    ('cb00e1a4-ba1c-5a44-b442-e99fbbbe8e8a'::uuid, 'Brazil'),  -- Treze PB
    ('0bb7dc1a-954f-5f32-b8e1-6b24449ef970'::uuid, 'Brazil'),  -- UD Alagoana W
    ('31f238ee-52a1-51ff-aeb0-1a3468fd6a43'::uuid, 'Brazil'),  -- Uniao RN W
    ('51b564ad-7db5-5371-8137-8fa8c366dbd8'::uuid, 'Brazil'),  -- União São João
    ('a56f5149-3de0-5b75-8e10-140d94007f61'::uuid, 'Brazil'),  -- Vasco U20 W
    ('f427e278-9558-51c6-b380-106e798e22e0'::uuid, 'Bulgaria'),  -- Akademik Svishtov
    ('8263dedf-368f-5d03-ac1e-ff064834f0cf'::uuid, 'Bulgaria'),  -- Bdin Vidin
    ('53482d14-f0b7-598d-b4cb-e3e264f9cf2f'::uuid, 'Bulgaria'),  -- Chernomorets Balchik
    ('ca2e15d5-4f1f-58ce-a39c-34ad51a7a82a'::uuid, 'Bulgaria'),  -- Dunav Lom
    ('cc53684b-1058-5306-a9fd-d24c54a9f805'::uuid, 'Bulgaria'),  -- Kariana Erden
    ('34f3bbb9-f7ef-5ffb-be39-ce510820e968'::uuid, 'Bulgaria'),  -- Krumovgrad
    ('bc2c8ff0-05c3-5848-8243-c847d0c7b3ba'::uuid, 'Bulgaria'),  -- Maritsa Plovdiv
    ('83d3f8dc-6aac-5b10-9588-236847fe4449'::uuid, 'Bulgaria'),  -- Neftochimic Burgas 1962
    ('dd0b43e8-7bba-5432-853d-4677ef3dd312'::uuid, 'Bulgaria'),  -- Septemvri Simitli
    ('388e39e3-0e1e-5f2b-b176-3e85ae7e4395'::uuid, 'Bulgaria'),  -- Sevlievo
    ('b550f930-3273-5318-8ec8-ddbf2726638c'::uuid, 'Bulgaria'),  -- Sozopol
    ('76a580fb-6528-5a4c-9775-7aa246813787'::uuid, 'Bulgaria'),  -- Spartak Plovdiv
    ('38b223b0-c44c-554b-802a-c17abf9fac2d'::uuid, 'Bulgaria'),  -- Vitosha Bistritsa
    ('56005b6b-01b1-5823-813a-e1f8ae8d2f16'::uuid, 'Canada'),  -- AFC Toronto
    ('3754983d-29db-5fe1-b190-7aff93382ea3'::uuid, 'Canada'),  -- Calgary Wild FC
    ('dc31e2c4-bfcb-549d-88f9-27ae73385239'::uuid, 'Canada'),  -- HFX Wanderers FC
    ('f175f3aa-0b18-5d6d-bf5d-1c193604b1b2'::uuid, 'Canada'),  -- Halifax Tides FC
    ('ad90ba3c-888f-5e38-8ed9-9d8f85dcb094'::uuid, 'Canada'),  -- Inter Toronto FC
    ('1db9b195-1b1f-551c-9d0d-1b70c1b8b683'::uuid, 'Canada'),  -- Montréal Roses FC
    ('e950e020-6084-5f51-84f1-3fb3f87bbda7'::uuid, 'Canada'),  -- Ottawa Rapid FC
    ('108909a6-a367-56b9-87f7-550aeac49802'::uuid, 'Canada'),  -- Pacific FC
    ('66081fe8-2b1f-565e-9499-72911c14f200'::uuid, 'Canada'),  -- Vancouver FC
    ('f5e50d14-fb1d-5273-9b11-a75a4f25d72d'::uuid, 'Canada'),  -- Vancouver FC
    ('bfc4a137-a820-5399-8234-dc2eca46e849'::uuid, 'Canada'),  -- Vancouver Rise FC
    ('4490f719-cb80-5278-ba18-aa547cdf78ee'::uuid, 'Chad'),  -- AS Psi
    ('6eb73ebb-4ccb-5f5b-846b-af881ffc8666'::uuid, 'Chad'),  -- Aigle FC
    ('72357b7d-d70c-5e94-9ab2-ed080ecefb8b'::uuid, 'Chad'),  -- Aiglons
    ('b336d4ae-e758-5d31-871e-43fb19f2db3c'::uuid, 'Chad'),  -- Aiglons HL
    ('d672f61e-1b06-5388-aa12-667dc1d9ac5e'::uuid, 'Chad'),  -- Eland de Derby
    ('840c8fa3-eea6-5062-9a72-8e204c58f944'::uuid, 'Chad'),  -- Elect Sport
    ('a6a5202e-2790-5d73-a47b-6e913603bfd5'::uuid, 'Chad'),  -- Elephant
    ('946546f7-73c0-520e-bc91-ad7b7fa43845'::uuid, 'Chad'),  -- Espoir
    ('ed2daecd-98ee-55bb-896a-e9e0ae19abd0'::uuid, 'Chad'),  -- Sante Abeche
    ('8d6b9fd5-66ac-5ec0-8293-3203a1e8cd4c'::uuid, 'Chad'),  -- UDM FC
    ('ec9b2510-47b9-5493-a9fe-4418dc3fa8e4'::uuid, 'Chad'),  -- Unisport de Doba
    ('f494700e-e69b-58d2-977c-67fa7bb50989'::uuid, 'Chad'),  -- Yves
    ('e59ba865-b336-59bc-8b04-2b9a581e59fc'::uuid, 'Chile'),  -- Puerto Montt
    ('1001d8bf-b1c0-5a66-97f6-8e6c6baca340'::uuid, 'Chile'),  -- San Luis
    ('b1c8438a-1141-5238-83da-6ad9df9f926a'::uuid, 'Chile'),  -- Unión San Felipe
    ('3c83b285-ab2f-58b9-a371-52e299c28c43'::uuid, 'China'),  -- Beijing Guoan
    ('32f8e3b4-42d0-5843-be28-38e3fe1ca538'::uuid, 'China'),  -- Chengdu Rongcheng
    ('2026ca84-099b-5692-9727-20b775cf49ad'::uuid, 'China'),  -- Chengdu Rongcheng FC
    ('ac520ceb-7971-503e-9d8e-85d0273ba625'::uuid, 'China'),  -- Chongqing Tongliang Long
    ('ed465c3d-8ac4-5cfd-9da9-03077e0a876f'::uuid, 'China'),  -- Chongqing Tonglianglong
    ('859e4946-ea9a-5d48-b8c4-4efd54a3c9c8'::uuid, 'China'),  -- Dalian Yingbo
    ('1cef7aa8-6af5-5af3-9793-4a7f51205b20'::uuid, 'China'),  -- Henan
    ('dc2c0bc7-dd60-57bd-93b2-37727a2fec15'::uuid, 'China'),  -- Henan FC
    ('7b64e296-a21b-5a5f-9cef-eed2f694ec11'::uuid, 'China'),  -- Liaoning Tieren
    ('c7831a66-c596-5714-a78d-33c3df2f5c72'::uuid, 'China'),  -- Qingdao Hainiu
    ('d3b2ad7d-48d4-5eb9-b4e3-571000db7196'::uuid, 'China'),  -- Qingdao Hainiu
    ('546843ba-6fc4-56a6-80af-a19c156ce889'::uuid, 'China'),  -- Qingdao West Coast
    ('0c10b281-617d-5a0b-bc3a-bf01b13c2c8f'::uuid, 'China'),  -- Shandong Taishan
    ('15e3cd19-f0bf-5ca8-b9e3-5b1683c2385f'::uuid, 'China'),  -- Shandong Taishan
    ('f7f6987b-a8e0-5567-a06d-2adf70bff4e0'::uuid, 'China'),  -- Shanghai Port
    ('6f21f7e9-f76f-5fe0-9522-974d5244aac4'::uuid, 'China'),  -- Shanghai Shenhua
    ('1007420a-7b52-5a2e-99a9-7b659bc2ba91'::uuid, 'China'),  -- Shenzhen Peng City
    ('ac19a28d-aa14-58a9-bf65-6c9db0c087b2'::uuid, 'China'),  -- Shenzhen Peng City
    ('45b7fd2a-efb1-548a-8014-8ce4162a9650'::uuid, 'China'),  -- Tianjin Jinmen Tiger
    ('4ff84f5e-3094-51c9-a670-cb27b6ece412'::uuid, 'China'),  -- Tianjin Jinmen Tiger
    ('f02c7fb6-8bff-577e-8dd7-9dab2485f895'::uuid, 'China'),  -- Wuhan Three Towns
    ('637dfaff-3865-5a41-86ab-feb478d183ab'::uuid, 'China'),  -- Yunnan Yukun
    ('9fc7a086-82e2-509f-8a2c-69ff3a4f1711'::uuid, 'China'),  -- Yunnan Yukun
    ('dbcae896-2572-58ae-9bb7-f41733615f7b'::uuid, 'China'),  -- Zhejiang
    ('99f56bc5-b304-5fc2-9e31-aa8d2db2bfa8'::uuid, 'Colombia'),  -- Cúcuta Deportivo
    ('696caf6f-b3f6-5d5f-8582-facb3bfc6d02'::uuid, 'Colombia'),  -- Jaguares de Córdoba
    ('b43153f0-8510-51d0-85d6-6f6d1e8bae54'::uuid, 'Costa Rica'),  -- C.S. Cartaginés
    ('45218f01-c1be-53da-be8b-9a64af1d97d5'::uuid, 'Croatia'),  -- Bijelo Brdo
    ('ae11208e-bb42-5d73-a6e1-ed59752c35ad'::uuid, 'Croatia'),  -- Cibalia
    ('d0251282-f56e-5a60-960b-a54bfd75d87c'::uuid, 'Croatia'),  -- HNK Orijent 1919
    ('ba2fb2e5-bb10-5875-8416-3b1345a748b5'::uuid, 'Croatia'),  -- Karlovac
    ('331d4a0c-255b-5356-a431-05657e02a9cb'::uuid, 'Croatia'),  -- Koprivnica
    ('ff6901eb-27f5-5f45-af98-315876ea73ca'::uuid, 'Croatia'),  -- Mladost Ždralovi
    ('2fe2d82a-30b7-5dd5-86e2-bff262646534'::uuid, 'Croatia'),  -- NK Bedem Ivankovo
    ('08b10d7a-e6ce-5884-bcdf-0921ec0a5ceb'::uuid, 'Croatia'),  -- NK Hrvatski Dragovoljac
    ('0f4986f2-5d5f-53ad-88fb-43b23b1fb182'::uuid, 'Croatia'),  -- NK Kustošija
    ('9f07f5a8-5a2e-551c-81e6-8bedc2288d1a'::uuid, 'Croatia'),  -- NK Radnički Dalj
    ('6f0ac8a9-5154-5fcc-921d-15c486a0ef3a'::uuid, 'Croatia'),  -- NK Slatina
    ('bff52639-d037-5752-81c7-19c5a625eeb4'::uuid, 'Croatia'),  -- NK Uskok Klis
    ('c457a0aa-eee5-5e2c-b7c9-29d30db522ff'::uuid, 'Croatia'),  -- NK Vardarac
    ('c3c518d1-c22d-5824-b355-3d87ec1a9f4a'::uuid, 'Croatia'),  -- NK Zadar
    ('023004a7-d669-55e7-81dc-d52824902f5f'::uuid, 'Croatia'),  -- Neretva
    ('9dffb4a3-5bd3-506e-af76-6c73ddaa2a18'::uuid, 'Croatia'),  -- Oriolik
    ('54d80d65-9bd0-5124-b834-4b602d0463af'::uuid, 'Croatia'),  -- Segesta
    ('edd26540-18e4-53c4-9ca5-0652e4fa61a7'::uuid, 'Croatia'),  -- Slavonija Požega
    ('631e117d-d5f3-5f61-aedb-b7575f691b1e'::uuid, 'Croatia'),  -- Tomislav Donji Andrijevci
    ('ce078616-4ac2-5a6e-ac29-924ab0de855a'::uuid, 'Croatia'),  -- Vukovar 91
    ('722d65f4-7ba7-50c2-9d41-56451beeb715'::uuid, 'Croatia'),  -- Zagora
    ('35153eb7-6970-53a5-a41d-58651570cdad'::uuid, 'Croatia'),  -- Zagorec
    ('6be83035-552f-5828-9e45-26c498cd397b'::uuid, 'Cyprus'),  -- AEZ Zakakiou
    ('13e2abf2-aa4b-54f1-9130-b57070168e53'::uuid, 'Czech Republic'),  -- Artis Brno
    ('2c9cc98e-f9a4-5687-8953-5e486ecf340c'::uuid, 'Czech Republic'),  -- Baník Ostrava
    ('bfad4c59-858d-5ee4-a38b-c182d96f747a'::uuid, 'Czech Republic'),  -- Bohemians 1905
    ('0e115bd1-281d-582e-b2f9-ee2c6305b808'::uuid, 'Czech Republic'),  -- Hradec Králové
    ('1f79872a-22d2-55c5-94da-554917037be1'::uuid, 'Czech Republic'),  -- Mladá Boleslav
    ('cc1ff55d-5551-58ce-8013-41967f0f630d'::uuid, 'Czech Republic'),  -- Pardubice
    ('8b6e0b93-82d2-5ed4-bd72-78e9ae8e404b'::uuid, 'Czech Republic'),  -- Slovan Liberec
    ('90d29bf4-0a94-5075-820a-d9fbba47fdf0'::uuid, 'Czech Republic'),  -- Slovácko
    ('2f1d777b-c4c4-594b-b7ab-777dfa5bf5fb'::uuid, 'Czech Republic'),  -- Teplice
    ('3eb85bf6-2d81-544f-9861-c5acb1e6b783'::uuid, 'Czech Republic'),  -- Zbrojovka Brno
    ('5f535748-da82-5b02-ab47-c14d8b5e1e3b'::uuid, 'Czech Republic'),  -- Zlín
    ('7dfdc38e-0883-53f4-a575-175dadc13f02'::uuid, 'DR Congo'),  -- Celeste
    ('b6e0015f-98dc-59e0-949b-20d3709060e7'::uuid, 'Denmark'),  -- AGF
    ('cd049b90-e1b4-5997-8a43-a618a174ae15'::uuid, 'Denmark'),  -- Aarhus
    ('23db5b72-11ab-5f28-90f7-7f7a80c408c2'::uuid, 'Denmark'),  -- Allerød FK
    ('b7e72dae-539c-5365-a4de-da478abfc281'::uuid, 'Denmark'),  -- Avarta
    ('3dd48c1e-8d28-54ff-a4ea-e4691e5ac289'::uuid, 'Denmark'),  -- Brabrand
    ('be24a629-c620-5c3d-8b85-b365cf26a52f'::uuid, 'Denmark'),  -- Brøndby IF
    ('acbf3a90-f0be-53e5-ad81-d27de9e7fed1'::uuid, 'Denmark'),  -- Espergærde IF
    ('66c62abf-2019-5e41-b580-efcc4696d0d4'::uuid, 'Denmark'),  -- FC Sydkysten
    ('d3887ee5-2295-5dd7-97ad-1db6e0a4ba1b'::uuid, 'Denmark'),  -- Frederikssund IK
    ('e67b2ecb-4d3d-5832-9395-3a81c8ebbff7'::uuid, 'Denmark'),  -- Fuglebakken KFUM Århus
    ('263d5a48-e605-59c1-80a2-e3db780e7824'::uuid, 'Denmark'),  -- Munkebo BK
    ('7ed51fa1-c5a2-51a8-9514-50bede2f3ee1'::uuid, 'Denmark'),  -- NB Bornholm
    ('e792f8d1-7344-59b1-ac7d-ed87924391f3'::uuid, 'Denmark'),  -- Nykobing
    ('85966765-950f-5e76-8cbf-1d1d2a5d69f4'::uuid, 'Denmark'),  -- OKS
    ('d9eb1e39-6a7b-5748-8f87-ee4f5ebd749a'::uuid, 'Denmark'),  -- SGI
    ('1ab8a0ce-ed4a-5cee-88c2-72a4ba7f8258'::uuid, 'Denmark'),  -- Skjold
    ('ba939f8c-2485-5e2e-ab8e-6706deae0afb'::uuid, 'Denmark'),  -- Skovshoved
    ('fd7d84cc-d244-55b7-a341-5418b5b0d84a'::uuid, 'Denmark'),  -- Såby Fodbold
    ('09680b4a-3a5d-5b64-b404-3bce752446a9'::uuid, 'Denmark'),  -- Sønderjyske
    ('9919ba79-0eae-5f76-b5d4-28403f0fd2f7'::uuid, 'Denmark'),  -- Tårnby FF
    ('df06e248-96c8-578a-9f11-70f089466afb'::uuid, 'Denmark'),  -- Vatanspor
    ('1081d7bf-2fbc-5458-9de4-a2790fc1f5c8'::uuid, 'Egypt'),  -- Abo Qir Semad
    ('8bfb6d55-1a3b-54e0-ba1d-92a5b9fdea7c'::uuid, 'Egypt'),  -- Al Mokawloon Al Arab
    ('6cfba725-572e-5e8a-b9db-0a4e9fa02ba5'::uuid, 'Egypt'),  -- Al Sharkeyah-ENPPI
    ('9a77b090-f093-5455-86dd-6bf011301452'::uuid, 'Egypt'),  -- Ceramica Cleopatra
    ('80c1c210-8b0c-5f30-99b9-40e91639e6bd'::uuid, 'Egypt'),  -- Ghazl Al Mahalla
    ('82be8d76-1760-5629-9220-8b8fb575fef6'::uuid, 'Egypt'),  -- Ghazl El Mahallah
    ('e7270896-cdf5-5e87-aeac-4b544988bf9c'::uuid, 'Egypt'),  -- Modern Sport
    ('4fd37261-b57c-5194-9898-6699377853fa'::uuid, 'Egypt'),  -- Modern Sport FC
    ('8a752eb5-3af9-584a-8f78-699612a4a2c7'::uuid, 'Egypt'),  -- Pyramids FC
    ('36f90771-30c6-558b-a7de-44bb2c288622'::uuid, 'Egypt'),  -- Smouha SC
    ('d2fb701b-d507-5f21-b1cb-64ec01b12185'::uuid, 'Egypt'),  -- ZED
    ('0ef072be-3366-5acf-9bf5-31156fee2444'::uuid, 'Egypt'),  -- ZED FC
    ('1cc094f7-bd0d-5845-ad09-950e91b78b29'::uuid, 'England'),  -- AFC Bournemouth U18
    ('46a3cd8a-5ad8-5506-942c-98272e094a8d'::uuid, 'England'),  -- AFC Rushden & Diamonds
    ('3199fb0a-1a37-56d7-9143-f1cac587fd89'::uuid, 'England'),  -- AFC Wimbledon
    ('825517c5-a80d-5550-b268-f7f865e229be'::uuid, 'England'),  -- AFC Wimbledon W
    ('c97ea174-abe6-505c-bfe1-04dff04cee8a'::uuid, 'England'),  -- Accrington
    ('6c6db76d-4ab4-5356-842a-e803e9de52ac'::uuid, 'England'),  -- Arsenal FC
    ('24a2fd13-da13-5318-ba36-f2f99c51f21c'::uuid, 'England'),  -- Arsenal U18
    ('47b974ff-4c99-5da6-b104-f4fc36cb4780'::uuid, 'England'),  -- Arsenal U18
    ('b8c8f47a-8655-5ac6-95fa-96ec053eed86'::uuid, 'England'),  -- Aston Villa FC
    ('22009bcc-aad3-5286-af55-00dbd6416a8f'::uuid, 'England'),  -- Aston Villa U18
    ('57df012f-310e-5e24-98f5-ed05c9311a9c'::uuid, 'England'),  -- Aston Villa U18
    ('394b74b8-b84d-52d7-9905-e4ea08acc6cd'::uuid, 'England'),  -- Aston Villa U21
    ('9e8f0671-60d8-59d3-a02a-c8efc68eb401'::uuid, 'England'),  -- Atherton Collieries
    ('8d8971c1-cacc-542f-914c-9fc59d51aed1'::uuid, 'England'),  -- Aveley
    ('cd1aa56c-68b1-5a02-9a67-ef7c806f52bc'::uuid, 'England'),  -- Birmingham City U18
    ('92e53044-76b1-5908-8b86-03f086bf2251'::uuid, 'England'),  -- Birmingham U18
    ('ce2c06bf-c844-5fbd-a2bf-4a20bfd2bd06'::uuid, 'England'),  -- Blackburn
    ('0a4c2d58-fdeb-5d76-9c1a-9f3d317ff26b'::uuid, 'England'),  -- Blackburn Rovers U18
    ('ed4cb3fc-5570-5ee4-96d4-03a72910b727'::uuid, 'England'),  -- Blackburn U18
    ('71d0d45e-8bee-5f83-9dd9-b1e71923cc16'::uuid, 'England'),  -- Blackpool
    ('69bc3098-bac8-5141-bd55-741389d4b3db'::uuid, 'England'),  -- Boldmere W
    ('f9232a4d-c1fb-513f-ba83-1f78608d7493'::uuid, 'England'),  -- Bolton U21
    ('fbe4391d-8160-52ec-9b91-d5a3200163b9'::uuid, 'England'),  -- Bournemouth U18
    ('3a69eea8-fbec-5210-aed3-728aa0ecf930'::uuid, 'England'),  -- Bournemouth W
    ('0ac6fc63-de90-5557-95e7-10d9e4ee9b3a'::uuid, 'England'),  -- Brentford
    ('738b3f20-5cfa-5618-8c66-0fb3b47ef114'::uuid, 'England'),  -- Brentford
    ('164188a4-e11e-58a7-a429-b2f60e739dd7'::uuid, 'England'),  -- Brentford U18
    ('d1ee0f72-c6a6-5381-a976-710972c48a47'::uuid, 'England'),  -- Brentford U18
    ('fd66d831-af7a-58f1-af49-4e1a4031e7eb'::uuid, 'England'),  -- Brentford W
    ('20fccd12-fa05-508d-a1a5-5c14f20f5acb'::uuid, 'England'),  -- Brentwood Town
    ('239ca201-c5a4-582e-a382-b51ebc49db12'::uuid, 'England'),  -- Bridlington
    ('727c664a-986c-52c3-b544-e87c4def85c1'::uuid, 'England'),  -- Brighton & Hove Albion FC
    ('0c58664f-0b55-505f-96bd-9cb30ceb5ee9'::uuid, 'England'),  -- Brighton & Hove Albion U18
    ('cbb0b21c-b229-5a95-b91a-c98d2a01b8ca'::uuid, 'England'),  -- Brighton & Hove Albion U21
    ('fbc3b228-1603-5899-acdb-d0a37a092806'::uuid, 'England'),  -- Brighton U18
    ('9503c08e-4c23-59b3-8d7e-7d9183d7def6'::uuid, 'England'),  -- Bristol City
    ('f94802b4-60bc-5ffd-950f-4d8a32477bd0'::uuid, 'England'),  -- Bristol Rovers
    ('7dad2c01-5986-5681-878e-3d7f78574c9c'::uuid, 'England'),  -- Burgess Hill Town
    ('cfb3a7be-1e6f-5b15-8be4-ae1905d716e5'::uuid, 'England'),  -- Burnley
    ('0171392c-c41b-5685-915e-ef7096ffa319'::uuid, 'England'),  -- Burnley U18
    ('fa734002-b6ba-5e21-911b-673a634b6a91'::uuid, 'England'),  -- Burnley U18
    ('0cc17d44-679a-52a7-bbda-e4ab2fd32d6c'::uuid, 'England'),  -- Burnley U21
    ('33749abe-9ffd-5200-b0bb-916c1a9e795b'::uuid, 'England'),  -- Burton
    ('f0f70ec2-9565-57e3-be6e-37699e6c8ee6'::uuid, 'England'),  -- Cambridge Utd W
    ('3b804f1a-ed5a-5eab-b837-a5cb842bda3e'::uuid, 'England'),  -- Carshalton Athletic
    ('46711874-e4f5-5863-861c-327f07cd8096'::uuid, 'England'),  -- Charlton
    ('6ce91cee-af45-57ed-bde7-56fc990a116f'::uuid, 'England'),  -- Chatham Town
    ('1bce6e8e-cad0-59db-8515-a5dab3354231'::uuid, 'England'),  -- Chelsea
    ('37ffcb95-c70f-56f9-ac14-6803041e2413'::uuid, 'England'),  -- Chelsea
    ('f92eec03-c5b6-55ed-9c82-56c08c55834d'::uuid, 'England'),  -- Chelsea FC
    ('5d2187a6-419e-5ceb-ac94-55031fe843c0'::uuid, 'England'),  -- Chelsea U18
    ('a1ffc7ce-0e1f-530d-acf4-66f0d2dc4910'::uuid, 'England'),  -- Chelsea U18
    ('c69a6ce1-29fc-50c3-9818-f9dcb091ab2f'::uuid, 'England'),  -- Cheltenham W
    ('3080ad28-382b-5760-b3d3-baecf674602e'::uuid, 'England'),  -- Cheshunt
    ('114e87d4-2cbe-55e1-8728-90262588a7f6'::uuid, 'England'),  -- Chester-Le-Street Town W
    ('66ce5591-2adb-533d-b4b8-82cbe106daac'::uuid, 'England'),  -- Clutch
    ('91948659-5fd9-598e-9823-562755d91f77'::uuid, 'England'),  -- Clutch FC
    ('1b5e6853-dcfe-56b3-82c5-c6cf4e61f793'::uuid, 'England'),  -- Coventry City
    ('21c6f977-cea1-5551-bb07-8ff204ddbf26'::uuid, 'England'),  -- Coventry City FC
    ('d6a57990-536e-58a9-ba24-079f164373c2'::uuid, 'England'),  -- Crawley
    ('21129080-201a-524d-b3e1-0d83a5222747'::uuid, 'England'),  -- Cray Wanderers
    ('6435478c-fcd5-5317-9614-0a1dc34a64d6'::uuid, 'England'),  -- Crewe W
    ('2123b3f7-7c54-53e8-9a5a-c21abeff1711'::uuid, 'England'),  -- Crystal Palace FC
    ('48f0a040-e7c0-52bf-9837-c19d30a36b51'::uuid, 'England'),  -- Crystal Palace U18
    ('5808ade3-f8dc-58c8-8748-e21d824e091a'::uuid, 'England'),  -- Crystal Palace U18
    ('8f8dda66-2375-53ec-b2d2-e5da3baa70b7'::uuid, 'England'),  -- Dartford
    ('55cf1fb6-de00-5009-b996-23bdab743998'::uuid, 'England'),  -- Deportrio
    ('78821133-3a08-5106-8415-b798956d33e4'::uuid, 'England'),  -- Deportrio
    ('b219c7e6-5c55-5968-ab22-aa36d5a7f8a4'::uuid, 'England'),  -- Derby County
    ('9dd56eb6-f799-5f88-9dfe-c73af6ec3c4b'::uuid, 'England'),  -- Derby County U18
    ('3416279d-eec9-5d8e-9764-38d12d238d9e'::uuid, 'England'),  -- Derby U18
    ('9ec37c1f-06dd-55f5-8e50-7b3d43b65a29'::uuid, 'England'),  -- Derby W
    ('73334f08-28b4-587e-bf42-dd41a756eda2'::uuid, 'England'),  -- Dulwich Hamlet
    ('c6b85e2b-6164-5204-9c70-c87fe652ec4d'::uuid, 'England'),  -- Dulwich Hamlet W
    ('4142c710-9faf-5d4e-8944-7a004e6a7791'::uuid, 'England'),  -- Eastbourne Borough
    ('f6f09331-a20f-58c9-8d69-9ce95e5a14d3'::uuid, 'England'),  -- Enfield Town
    ('489a0b7d-f8e3-56a0-a3c1-8a9f6441f453'::uuid, 'England'),  -- Everton FC
    ('1919fb02-440f-52b9-9fd5-f2384bf7b0a6'::uuid, 'England'),  -- Everton U18
    ('ccd382f2-90b6-53e9-983f-b5e03a8cc7dc'::uuid, 'England'),  -- Everton U18
    ('43c619f3-026a-56a1-ac5d-98c8a81c4e9b'::uuid, 'England'),  -- Exeter W
    ('e0febfda-0719-5d2a-834d-2779c6d73ab7'::uuid, 'England'),  -- FC Halifax W
    ('e5ed2ee4-d42e-5c8d-9b84-68aa2a78a524'::uuid, 'England'),  -- Fulham
    ('d74e0f17-1539-59cd-81b7-3113e23c5212'::uuid, 'England'),  -- Fulham FC
    ('402adc0d-469a-5aea-8ba5-837364cb4e95'::uuid, 'England'),  -- Fulham U18
    ('eb330bc5-f0ab-5f72-a6bb-082856445b45'::uuid, 'England'),  -- Fulham U18
    ('9f2d8952-917d-509c-8600-ccce62402f77'::uuid, 'England'),  -- Fulham W
    ('92e891dc-59cc-50fa-92a0-fc45a5e105ca'::uuid, 'England'),  -- Gillingham
    ('020f10d7-4abe-5997-bb45-96a1ee005477'::uuid, 'England'),  -- Gold Devils
    ('eab43669-5086-5b4c-a5fd-07debf7974c2'::uuid, 'England'),  -- Gold Devils
    ('a5835e14-4c48-59d8-b3f1-889d318c25fb'::uuid, 'England'),  -- Hashtag
    ('3628a837-b45c-5fb7-a6f5-dc380b8f0b8d'::uuid, 'England'),  -- Hashtag W
    ('ab45c91a-86a6-548e-a052-32d0d779ba57'::uuid, 'England'),  -- Havant & W
    ('f403aa95-1c51-52d2-ada0-7615df0480f0'::uuid, 'England'),  -- Havant and Waterlooville
    ('0bfafa02-1dab-5f1d-a106-1f57eee5c66c'::uuid, 'England'),  -- Huddersfield W
    ('5d9e119b-e9ff-569d-adfc-ef0f79164623'::uuid, 'England'),  -- Hull City
    ('48f24a7e-4b57-5483-92e8-3abbe9293851'::uuid, 'England'),  -- Hull City AFC
    ('7cd679bf-392c-5551-ab92-9beeb96f56e1'::uuid, 'England'),  -- Hull W
    ('519fac3e-5100-5516-b5e5-1295c4ea2177'::uuid, 'England'),  -- Ipswich Town
    ('8b9274a7-22ff-5984-931a-2ef12a5973f8'::uuid, 'England'),  -- Ipswich Town FC
    ('6a4e6060-a6ab-55bc-a4f6-79a9d1dc7e52'::uuid, 'England'),  -- Ipswich Town U18
    ('c86e77a2-53cb-51c5-a414-05f178008943'::uuid, 'England'),  -- Ipswich U18
    ('d8e1a1f8-0678-5806-bd1d-6f71a040f421'::uuid, 'England'),  -- Keynsham Town W
    ('8a1eec03-7d1f-510f-9ff4-d248f17ad728'::uuid, 'England'),  -- Leafield Athletic W
    ('88c62965-935c-53a5-ad03-cdc8283cec35'::uuid, 'England'),  -- Leatherhead
    ('d1cde554-e9ec-5aa6-89b4-27e716b8d028'::uuid, 'England'),  -- Leeds U18
    ('0d227c40-f042-5602-bbff-735045817190'::uuid, 'England'),  -- Leeds United
    ('cfdddb19-0dc8-5f73-b43d-5d7895064548'::uuid, 'England'),  -- Leeds United FC
    ('79208db4-7636-5c31-b838-124a932eddff'::uuid, 'England'),  -- Leeds United U18
    ('edc7108d-f2ed-57c3-9753-0f9345e992e9'::uuid, 'England'),  -- Leeds United U21
    ('32ac1cbb-5f6a-5833-a5f6-49963b7ef771'::uuid, 'England'),  -- Leeds W
    ('368abdc5-98cf-5e0e-aae2-11decd5c150f'::uuid, 'England'),  -- Leicester
    ('698abb6e-4ad7-5507-a549-8b160c882c2d'::uuid, 'England'),  -- Leicester City U18
    ('70c78fa2-cba9-5f68-9144-9dda89914ddf'::uuid, 'England'),  -- Leicester U18
    ('e5f45d0b-ea99-5cd2-8e3f-5979d6433290'::uuid, 'England'),  -- Lewes
    ('c4d26b9f-a655-59f6-bf32-56a7cee98646'::uuid, 'England'),  -- Lewes W
    ('aa612e87-7467-5309-a137-31a1a7b49ef5'::uuid, 'England'),  -- Liverpool FC
    ('1d67b170-1cec-5779-8570-38003125150a'::uuid, 'England'),  -- Liverpool Feds W
    ('49193775-9534-5f47-b95a-d82af67d1b66'::uuid, 'England'),  -- Liverpool U18
    ('b22eac41-0ed3-51c4-b76f-006bf9906f13'::uuid, 'England'),  -- Liverpool U18
    ('26d6a18e-5654-5ce2-9566-a550e3f4aa84'::uuid, 'England'),  -- Liverpool U21
    ('65104b3e-13c9-52d7-ba27-afdf55a9322d'::uuid, 'England'),  -- Liverpool U21
    ('d3114af2-66cd-5e36-9604-560abecc33aa'::uuid, 'England'),  -- Loughborough Lightning W
    ('e9329adc-8394-5259-9907-209bb3dd14c5'::uuid, 'England'),  -- Luton
    ('281414a9-60af-5c3a-81f7-31f512b6d0cb'::uuid, 'England'),  -- MK Dons W
    ('ce364571-0789-5bf6-82bb-a5ccbd6fb4f3'::uuid, 'England'),  -- Maldon & Tiptree
    ('9762381d-0f94-548c-bcca-e38dfaadee0a'::uuid, 'England'),  -- Manchester City FC
    ('bf889558-ef3e-5ee8-89bd-84f7acf44fe6'::uuid, 'England'),  -- Manchester City U18
    ('0b79092e-3c74-5f14-bf9c-6dc0f2884fd2'::uuid, 'England'),  -- Manchester City U21
    ('a8bb8309-567e-51ac-a817-28e7c8f968d7'::uuid, 'England'),  -- Manchester United FC
    ('104fb1aa-49e9-526d-a716-3f27b5e0fdaa'::uuid, 'England'),  -- Manchester United U18
    ('59b7d03d-ff3c-5b8d-9924-7aaaf6352bcd'::uuid, 'England'),  -- Manchester United U21
    ('a9556a76-3bf5-586a-9c55-5d1239abec04'::uuid, 'England'),  -- Manchester Utd U18
    ('4cdf9f09-8174-5f83-a406-c557b8b11d46'::uuid, 'England'),  -- Mancunian Unity W
    ('b44969be-5d4f-56fa-adf3-09ba297d71da'::uuid, 'England'),  -- Mansfield
    ('2c267c29-bbea-531d-9321-4c65f2bf3e00'::uuid, 'England'),  -- Middlesbrough
    ('67de69c3-654d-5ae4-8156-b22cfb039bf9'::uuid, 'England'),  -- Middlesbrough U18
    ('7b6864b9-4339-599f-84d2-de51b9897d49'::uuid, 'England'),  -- Middlesbrough U18
    ('c88a6a49-f1ea-56ef-8824-2c319db09329'::uuid, 'England'),  -- Middlesbrough W
    ('7f62855c-257a-5929-9fd4-bd654b9cb00a'::uuid, 'England'),  -- Millwall
    ('bedb8df9-6f2c-5e1c-a2d9-e88b7b5472da'::uuid, 'England'),  -- Millwall
    ('d7e66146-b5d0-5f96-8a98-13d769293da7'::uuid, 'England'),  -- Moneyfields W
    ('8f64cce3-f7b5-574b-b381-de7c801f21ba'::uuid, 'England'),  -- N5
    ('ae1c714d-30eb-56e6-99a0-926f1a389a92'::uuid, 'England'),  -- N5 FC
    ('ea5bebe4-b4bd-5703-91c1-2daf068c28eb'::uuid, 'England'),  -- NDL
    ('6e920528-1e5a-5ce3-b3ec-52c448ecc15c'::uuid, 'England'),  -- NDL FC
    ('7facd699-fd26-5344-a640-37fd1bcb149d'::uuid, 'England'),  -- Newcastle
    ('3770524c-2472-5209-b9a7-7b524a9cc78a'::uuid, 'England'),  -- Newcastle United FC
    ('feecc607-00ff-511a-8345-72a47eb0aa57'::uuid, 'England'),  -- Newcastle United U18
    ('ccbc6656-77ee-571e-9b2b-0928496b6b6f'::uuid, 'England'),  -- Newcastle Utd U18
    ('1668314d-43d3-5965-8c0c-8bf084a60b01'::uuid, 'England'),  -- Norwich
    ('d0395c4d-a5ff-5e2b-9303-b6a6dd4a9b42'::uuid, 'England'),  -- Norwich City U18
    ('cd3b2ed4-6139-58ab-bbd5-06df2dcbd0ce'::uuid, 'England'),  -- Norwich U18
    ('15d6b577-b8a1-560a-86ae-1077c6335a90'::uuid, 'England'),  -- Norwich W
    ('8457427f-0292-5895-9628-49dc7914d510'::uuid, 'England'),  -- Nottingham
    ('ba17aa49-af49-59fd-8afe-9aa4daefcea9'::uuid, 'England'),  -- Nottingham Forest
    ('925cd611-597f-5557-bca9-ab79c8195354'::uuid, 'England'),  -- Nottingham Forest U18
    ('ce65108d-14b1-5375-9034-bbf5affbbdf5'::uuid, 'England'),  -- Nottingham U18
    ('5d32d85b-5501-5425-837b-141f975cfdcd'::uuid, 'England'),  -- Oxford Utd
    ('ff08e55b-cdf7-5793-a9ad-ef24fe1bede8'::uuid, 'England'),  -- Oxford Utd W
    ('2f87c344-6e12-5c8c-95d5-7afd389f77c8'::uuid, 'England'),  -- P17 FC
    ('fcbf45dd-f0ad-553c-8e99-34443dd1edcb'::uuid, 'England'),  -- P17 FC
    ('9084a01e-c8fa-506a-83a9-372b15479f7a'::uuid, 'England'),  -- Peterborough
    ('00951399-cc75-5f5d-bc77-058a408011e9'::uuid, 'England'),  -- Peterborough W
    ('52feedaa-3d04-5789-95f2-eacfce33b014'::uuid, 'England'),  -- Plymouth W
    ('a00a4fa8-5d15-506b-b090-ade236aecf7d'::uuid, 'England'),  -- Portsmouth W
    ('b08e94a2-54fd-508b-ad73-01a3349034dc'::uuid, 'England'),  -- Preston
    ('d3b39f60-cc09-57e9-9bb8-5214709bccb8'::uuid, 'England'),  -- Preston North End
    ('0bfb9395-4bbd-5bf3-a155-141eca5efa9f'::uuid, 'England'),  -- Prime
    ('105cb0fd-a94a-5ab0-95a7-a9b3cebb1e7d'::uuid, 'England'),  -- Prime FC
    ('41edf6b6-58a8-50b2-9b61-275404616358'::uuid, 'England'),  -- QPR
    ('1c788d18-ce3e-5757-9e06-e6f7df84306d'::uuid, 'England'),  -- RTG FC
    ('5dc3ab09-7dac-55da-8d57-d9b549fc8b23'::uuid, 'England'),  -- RTG FC
    ('16776394-2ca6-50cc-b13d-e6abb8fb7b28'::uuid, 'England'),  -- Ramsgate
    ('bf6f690d-e770-526f-83eb-fd9aaa0786da'::uuid, 'England'),  -- Reading U18
    ('e5e15876-8c0d-569b-8958-71f3f4947f87'::uuid, 'England'),  -- Reading U18
    ('0fc25a98-2470-5f94-8816-f850fce8a1d6'::uuid, 'England'),  -- Real Bedford W
    ('7712e761-2c84-5e66-89f0-87e0606cbc2b'::uuid, 'England'),  -- Rugby Borough W
    ('0720d2c1-429b-518f-8186-0d7e36f12027'::uuid, 'England'),  -- SDS
    ('849a6cd0-c7e5-5981-aa88-74d24617f48d'::uuid, 'England'),  -- SDS FC
    ('08b07509-6462-5f85-bbec-6e507f7bcf9e'::uuid, 'England'),  -- SE Dons
    ('03e65251-1c91-57e0-84a7-a1f07bb00b3c'::uuid, 'England'),  -- Salford
    ('5d3304e0-0906-5f6c-8a98-c9093239cb24'::uuid, 'England'),  -- Sheffield United
    ('197bb139-2f1f-5cdf-892e-4a6351f8fe39'::uuid, 'England'),  -- Sheffield Utd
    ('f6239ed5-c9ee-51a2-8795-6d2e75cdcc42'::uuid, 'England'),  -- Sheffield Wed
    ('afa33879-08a2-54db-aa2e-84b95f657869'::uuid, 'England'),  -- Southampton
    ('21e4470d-40cb-5a88-bbc3-f88fbddc727c'::uuid, 'England'),  -- Southampton U18
    ('c0c9fc0c-9d22-529e-8729-76513d1dc5b1'::uuid, 'England'),  -- Southampton U18
    ('8de92552-7928-5cf6-8a96-78de9cb38dca'::uuid, 'England'),  -- St Albans
    ('f4ef867a-fad3-5878-9fbb-ec01843688ae'::uuid, 'England'),  -- Stafford Rangers
    ('e5ee3ad9-4fe9-5d50-9833-deae205af8bb'::uuid, 'England'),  -- Stanway Rovers
    ('c692ebca-79c7-5b92-8f2e-df7ff4cf10db'::uuid, 'England'),  -- Stevenage
    ('31464c86-e43f-513a-b141-5aa648607c26'::uuid, 'England'),  -- Stockport County
    ('a3c0cfcf-6fb5-5190-b19d-4c3afb75c51e'::uuid, 'England'),  -- Stockport W
    ('06cd253c-8025-5ec2-b0b2-a1c89c05b038'::uuid, 'England'),  -- Stoke
    ('d4cb1e43-7454-5ad9-bd0d-128d6c75122e'::uuid, 'England'),  -- Stoke City LFC W
    ('0f39806c-58c4-503e-aa5d-bf9a2568688c'::uuid, 'England'),  -- Stoke City U18
    ('48f34370-5b0e-5fd3-b1f2-6501c29ee691'::uuid, 'England'),  -- Stoke City U18
    ('a67fae96-a4a3-5257-8233-9efedfa38ce8'::uuid, 'England'),  -- Sunderland AFC
    ('ae2db867-3701-5e12-b60c-a4941c50b270'::uuid, 'England'),  -- Sunderland U18
    ('b8082b9a-4e10-5ff4-a23c-07a685dcdee4'::uuid, 'England'),  -- Sunderland U18
    ('816b27ae-8d3f-599b-8e03-fd79f18be3e7'::uuid, 'England'),  -- Sunderland U21
    ('0937935c-45d7-5713-8424-36daa8d2c43f'::uuid, 'England'),  -- Sutton
    ('5a1ad3fb-f927-5ca6-a7ed-24974a045974'::uuid, 'England'),  -- Swindon
    ('4c5a7a9e-4fcc-5493-96ea-b4ab8165c9d5'::uuid, 'England'),  -- Swindon W
    ('270ab6f4-cd0f-5e4e-adcb-1549cafc2f06'::uuid, 'England'),  -- Tadley Calleva
    ('e8c66334-db4e-5774-9666-b074b54b101f'::uuid, 'England'),  -- Three Bridges
    ('0ed5c4e3-a882-5698-843a-5acfe89845c5'::uuid, 'England'),  -- Toma
    ('1f151b6d-c63b-5c44-8f40-2364e35a5cbf'::uuid, 'England'),  -- Toma
    ('7455467d-dca7-5451-a087-0ab91e2cde84'::uuid, 'England'),  -- Tottenham
    ('b34a57ce-fcb0-55dd-a234-52121854544f'::uuid, 'England'),  -- Tottenham Hotspur
    ('4bb94763-fc1f-59f2-8903-8eb5db80c9ec'::uuid, 'England'),  -- Tottenham Hotspur FC
    ('e62ea0cb-e93f-5377-af39-fe08a53a3b32'::uuid, 'England'),  -- Tottenham Hotspur U18
    ('de3a8e8c-d770-5846-8d5d-ac97e5897810'::uuid, 'England'),  -- Tottenham U18
    ('850615f6-081a-58e1-a209-f035bac3a382'::uuid, 'England'),  -- VZN
    ('578af9b9-b288-57a5-b3aa-11f638da8cc8'::uuid, 'England'),  -- VZN FC
    ('31cf8130-584d-535f-b3b1-26abd90cd71a'::uuid, 'England'),  -- Warrington Rylands
    ('b60bb063-a8a2-5b51-9e9f-de2c1f0a59c9'::uuid, 'England'),  -- Watford
    ('f661fc76-d953-54cf-ada7-14f01061b6db'::uuid, 'England'),  -- Welling United
    ('bd707e9f-e9dc-5659-8f25-1750527e1d35'::uuid, 'England'),  -- Wembley Rangers
    ('d402ff76-d37a-5082-9a38-4ec843c0f1e0'::uuid, 'England'),  -- Wembley Rangers
    ('ddb0ab3b-812f-56b3-8f3c-3a1f3a6c6a1b'::uuid, 'England'),  -- West Brom
    ('2bc24790-db4e-568e-a271-b748a03f357e'::uuid, 'England'),  -- West Brom U18
    ('3f2ac7b0-13a3-526d-bc91-6de96580c50b'::uuid, 'England'),  -- West Brom W
    ('39fe3157-9f87-5e72-9c55-41ea42f4e1a5'::uuid, 'England'),  -- West Bromwich Albion U18
    ('95f15100-9479-58b3-888f-263df950ef8b'::uuid, 'England'),  -- West Ham
    ('b17a5bd5-01d3-5e81-b6fd-d9fc260242ae'::uuid, 'England'),  -- West Ham U18
    ('9cc64a85-6fdd-54e9-9355-5d2403277cb3'::uuid, 'England'),  -- West Ham United FC
    ('71e1524f-8f54-590c-ae8f-53e81058911d'::uuid, 'England'),  -- West Ham United U18
    ('5c8ffcb5-8b7b-50ec-bda2-a9520435f7e0'::uuid, 'England'),  -- Weymouth
    ('7efdba24-adc7-5724-8a2b-295767ab7ed7'::uuid, 'England'),  -- Whitehawk
    ('38060d69-d8df-5d33-94bf-09a6aedffc62'::uuid, 'England'),  -- Whyteleafe
    ('6f3a2447-0ea1-5bbc-9587-508e504ae648'::uuid, 'England'),  -- Wingate & Finchley
    ('58207352-8e78-50df-bc11-488b7c56cf20'::uuid, 'England'),  -- Wolverhampton Wanderers FC
    ('a75211fd-407e-5772-8be4-1a41ac78bdc9'::uuid, 'England'),  -- Wolverhampton Wanderers U18
    ('f4099f4b-9d9a-536d-b3c2-3e764f9751a9'::uuid, 'England'),  -- Wolves
    ('d4084312-8e65-56de-a3be-be7147a4274c'::uuid, 'England'),  -- Wolves U18
    ('c4b61471-18ae-5f49-bcd9-76b9da7485cb'::uuid, 'Faroe Islands'),  -- FC Suðuroy
    ('500e973e-3fb9-5af4-8e27-81592f4588f8'::uuid, 'Faroe Islands'),  -- Fuglafjørdur
    ('53ede080-2da8-59ae-814f-d7ad1c8d96a7'::uuid, 'Faroe Islands'),  -- Klaksvik
    ('ff14247b-701f-5cca-92c8-e14ffe682f3c'::uuid, 'Faroe Islands'),  -- TB Tvøroyri
    ('2c516b83-3387-51b7-b6c9-1f8858bb9045'::uuid, 'Finland'),  -- FC Inter Turku II
    ('396a1525-57e4-56fa-a2c5-7382d80c7978'::uuid, 'Finland'),  -- FC Jazz
    ('cc6253b2-ab96-59ef-af21-ca17d9f48718'::uuid, 'Finland'),  -- FC KTP
    ('24aa3842-bcaf-5aa6-8f80-2e3b668044b1'::uuid, 'Finland'),  -- FC Lahti
    ('cc238bbd-045c-58d5-aef2-405229dedd32'::uuid, 'Finland'),  -- FF Jaro
    ('9e3f5ec8-4629-5c7f-8384-870f5fd36759'::uuid, 'Finland'),  -- HJK (W)
    ('5d21e379-d0b4-5707-9a93-ba63022f28dd'::uuid, 'Finland'),  -- HJK Akatemia (W)
    ('af03ceab-bb1d-5bc9-9911-4ad5e7a5db93'::uuid, 'Finland'),  -- HJS (W)
    ('09cd3b1b-8a3d-5397-bc83-fd9267ed0fe9'::uuid, 'Finland'),  -- HPS (W)
    ('61d26cf6-e3a9-55e9-b266-b90f023784f2'::uuid, 'Finland'),  -- IF Gnistan (W)
    ('4b6e629f-b2ec-55b9-8ace-c05c91cc8ccf'::uuid, 'Finland'),  -- IFK Mariehamn
    ('75e2547d-7411-5219-a457-14f762611247'::uuid, 'Finland'),  -- Ilves
    ('a9fdd01e-4520-5d39-880b-f20a49cb0531'::uuid, 'Finland'),  -- Ilves
    ('501ed917-a2f3-5fdf-a74b-dfce2e9c4769'::uuid, 'Finland'),  -- Ilves (W)
    ('b22b1f2a-92c6-56dc-90cc-f5d5e103c6a1'::uuid, 'Finland'),  -- JJK Jyväskylä
    ('7f36daa9-841b-5599-b906-ad8d4fc79ce0'::uuid, 'Finland'),  -- Jaro
    ('38127cac-236b-5799-b209-3dd7df83fa03'::uuid, 'Finland'),  -- JyPK (W)
    ('d8f053c9-3492-5c79-bcb4-4a358e241805'::uuid, 'Finland'),  -- KPV
    ('047b09f4-0179-5281-951c-06da05b64c84'::uuid, 'Finland'),  -- KTP (W)
    ('0959c095-3c3e-520c-93ce-e358878e5335'::uuid, 'Finland'),  -- KuPS (W)
    ('86466e94-3d67-5f07-8b3c-33304786d204'::uuid, 'Finland'),  -- KuPS Akatemia
    ('9cdda9eb-b1aa-5539-a0c2-f400fe848c67'::uuid, 'Finland'),  -- Mariehamn
    ('95f2f229-1c2b-5c83-9b9e-756a9f599c0d'::uuid, 'Finland'),  -- NJS (W)
    ('bd59bae5-4c36-5bed-80e4-9c49aeed2c0a'::uuid, 'Finland'),  -- OLS
    ('92ea1afc-1f08-58a9-a50b-b0ea6e76685b'::uuid, 'Finland'),  -- ONS (W)
    ('4bf938ae-a907-59c4-a461-7fe8ba144bf9'::uuid, 'Finland'),  -- PK Keski-Uusimaa
    ('a677f668-6b85-5a30-a56a-90ae6239eddc'::uuid, 'Finland'),  -- PK Keski-Uusimaa (W)
    ('4d97303f-3eb8-5683-8781-1f29c88bbfc7'::uuid, 'Finland'),  -- PK-35 (W)
    ('1f9a199e-9ea0-5160-a799-7493db80f9ce'::uuid, 'Finland'),  -- RoPS
    ('9f37e7c1-4040-59fd-abea-40b81029153a'::uuid, 'Finland'),  -- SJK
    ('1979803d-6450-5556-b789-c658b782d8ab'::uuid, 'Finland'),  -- SJK Akatemia
    ('c03b839b-5044-54b0-8b26-6d79574b30d9'::uuid, 'Finland'),  -- SalPa
    ('6573f0b6-37e3-5f8a-9c14-690002eeba6a'::uuid, 'Finland'),  -- TPS
    ('93de9c8e-28d7-596f-868a-0d92824abac9'::uuid, 'Finland'),  -- TPS
    ('557bd7b1-cb10-5fb0-9703-44941556f32c'::uuid, 'Finland'),  -- TPS (W)
    ('70919cdc-dc15-53a9-a5c0-0e1b43bcef42'::uuid, 'Finland'),  -- TPV
    ('e88402e0-57ab-5f62-bded-10228bffab8f'::uuid, 'Finland'),  -- Tampere United
    ('f2ab361b-1c4c-5f00-a925-2b5d5a0f170a'::uuid, 'Finland'),  -- VJS
    ('c55f7590-682a-540d-897c-e9660f473686'::uuid, 'Finland'),  -- Åland United (W)
    ('b24ef727-0238-52c5-a6aa-b2dff03eee6a'::uuid, 'France'),  -- Angers
    ('99843c05-c0d4-506f-aee8-bd0c2b3755cb'::uuid, 'France'),  -- Auxerre W
    ('95b643ee-baa6-56ec-8aa6-8f7435c2d8aa'::uuid, 'France'),  -- Avranches
    ('4c699d23-c938-5df2-9ccd-2976c2aa2c43'::uuid, 'France'),  -- Bourges 18 W
    ('c8d5b618-9538-5a07-9d99-b42cdee2f61c'::uuid, 'France'),  -- Brest
    ('e5986dc6-12aa-51ca-bc6f-e404179bafaf'::uuid, 'France'),  -- Brest
    ('0f8d3952-8293-5a05-98f2-aea1139156d5'::uuid, 'France'),  -- Cannes W
    ('7972bb97-3081-50e4-bfa0-74a5b46cba5b'::uuid, 'France'),  -- Chantilly
    ('1c49e7fc-1604-550f-b767-9be1ac310e57'::uuid, 'France'),  -- Cholet
    ('12d6b3a4-9307-57ab-8acf-40d644839fff'::uuid, 'France'),  -- Créteil
    ('1f86a84b-5c17-504f-812e-c54d14ae9d8f'::uuid, 'France'),  -- Dijon
    ('f58398b2-e6d8-5725-874d-bf4c9b72c1a1'::uuid, 'France'),  -- FC Bastia-Borgo
    ('f18a7f71-e760-5fec-bee3-4b9767252e04'::uuid, 'France'),  -- Furiani Agliani
    ('cf1632b9-7f44-5ee4-a2e3-9b6605011a44'::uuid, 'France'),  -- GOAL FC
    ('3ed566b8-4b4f-51a8-80bf-9027531ccc89'::uuid, 'France'),  -- Grenoble W
    ('7ef7b55b-2f07-5875-8a6c-6662b2947a4a'::uuid, 'France'),  -- La Roche VF
    ('2c26e835-b420-5e2e-ba0f-905df3b225c7'::uuid, 'France'),  -- Le Mans W
    ('56c0bd0d-71d9-597b-b4fa-a62a952cbacf'::uuid, 'France'),  -- Lille W
    ('ce300966-8182-592d-aa97-e0ef75236d05'::uuid, 'France'),  -- Lyon La Duchere
    ('6062a27a-3a4c-58c0-983b-d8116626d0af'::uuid, 'France'),  -- Marignane/Gignac FC
    ('45ffdbc7-4d65-5957-b8b5-f6c32dfeb72f'::uuid, 'France'),  -- Metz
    ('64eeba45-a44b-5347-9407-9d32c2cd154d'::uuid, 'France'),  -- Metz
    ('eaca4911-732b-5f43-9899-914f0695fc86'::uuid, 'France'),  -- Metz W
    ('c4d70431-5e0b-5ccd-b85a-92bf1cbea01c'::uuid, 'France'),  -- Montlouis
    ('aeae0df4-3353-5682-badf-b4b882fc17a1'::uuid, 'France'),  -- Nîmes
    ('e5b2542a-4f52-5cb9-b95e-b3d817d4b113'::uuid, 'France'),  -- Oberlauterbach
    ('05db7606-b5c4-5e5d-b721-781492fb3492'::uuid, 'France'),  -- Paris FC
    ('6161e4e8-ba9d-57b5-a92b-57f60da09951'::uuid, 'France'),  -- Paris FC
    ('0723891e-a1cc-56b6-8c55-da082139fec1'::uuid, 'France'),  -- Pontarlier
    ('08ba2969-b794-5b30-a0d8-6e6370d9dd93'::uuid, 'France'),  -- Racing CFF
    ('646d5d43-4054-5373-821c-fae34a7fbaa2'::uuid, 'France'),  -- Roubaix W
    ('9b4a38f3-deb4-5013-b31d-a30c05f4ec88'::uuid, 'France'),  -- Saint-Pryve
    ('9c2a8638-58d6-5710-a984-5c72938724a1'::uuid, 'France'),  -- Sedan
    ('f0c1fd3f-7d72-5853-9862-68e8c1260d09'::uuid, 'France'),  -- Sete
    ('8ae73046-1cf0-5fbc-88b8-7f9c78a0d289'::uuid, 'France'),  -- Stade Bordelais
    ('87b893c7-1d4b-5bde-9991-f4f198a3d82f'::uuid, 'France'),  -- Stade Briochin
    ('07b5a27c-013f-5799-9f9d-b05ef0327fe8'::uuid, 'France'),  -- Strasbourg
    ('6f2af381-0ad5-5c61-a896-154d91c3cfe5'::uuid, 'France'),  -- Thonon Evian W
    ('3596ee0c-7614-5194-b023-5f6b2c48ea48'::uuid, 'France'),  -- Troyes
    ('df3991f3-7471-534d-86dd-710ee3238693'::uuid, 'France'),  -- Troyes
    ('423f7253-14c4-5933-a0ab-60dff27b5a10'::uuid, 'France'),  -- USLPV
    ('fc1f54db-95c1-5537-aa30-cb0c3bd3f312'::uuid, 'France'),  -- Épinal
    ('0e5921e8-bcde-5a41-a123-2f6574c1a2e3'::uuid, 'Gabon'),  -- Bitam
    ('c6768cf1-3928-5454-8d5e-d56157a8d49d'::uuid, 'Gabon'),  -- CF Mounana
    ('26d62bfe-57fd-5aa5-ab1d-d51d750c9737'::uuid, 'Gabon'),  -- FC Libreville
    ('c9d45533-edc2-5f9e-8904-3fe6d57747d6'::uuid, 'Gabon'),  -- Lozo
    ('3756091f-c9ac-5f56-9fd5-b4f132bd7ebd'::uuid, 'Gabon'),  -- Mangasport
    ('a605b806-7687-54e5-99b3-571195c071a5'::uuid, 'Gabon'),  -- Mberi Sportif
    ('90bd2f11-889e-5bbe-a9fa-b3f97e236e1a'::uuid, 'Gabon'),  -- Missile
    ('70c5e1b7-f373-56c2-bac2-754fc8029712'::uuid, 'Gabon'),  -- Ogooue
    ('5a853d1c-22a7-569f-9ec5-96f13c4cecf9'::uuid, 'Gabon'),  -- Oyem AC
    ('7b5a459a-bffe-5799-a829-3af59fd5837d'::uuid, 'Gabon'),  -- Pelican Lambarene
    ('397c50f2-af8b-5bb3-8514-0590742f247b'::uuid, 'Gabon'),  -- Stade Mandji
    ('809270ff-d29e-5351-a627-232ff10b4a31'::uuid, 'Gabon'),  -- Stade Migoveen
    ('4ddf9e86-d8a4-5192-8f1a-9a953dee2773'::uuid, 'Gabon'),  -- US Oyem
    ('f348369e-660f-5d58-9b4e-bdf2f5adeb89'::uuid, 'Gabon'),  -- Vautour
    ('8fcac114-f8a5-5b62-b893-7799ab61026c'::uuid, 'Gambia'),  -- BST Galaxy
    ('1554b2e8-1c13-5629-88bb-a0b5c8351f58'::uuid, 'Gambia'),  -- Bombada
    ('22f2f883-d022-5a74-adc0-269d1d1cb366'::uuid, 'Gambia'),  -- Brikama U.
    ('747c7edc-7244-525b-8277-ee6e55314cd1'::uuid, 'Gambia'),  -- Colley Stars
    ('a0d99f04-2707-583c-b6b4-d50692fcbc92'::uuid, 'Gambia'),  -- Dutch Lions
    ('2b7b2821-c9e2-5950-9c67-73f388e24c10'::uuid, 'Gambia'),  -- Falcons
    ('e2f9dd60-9f97-5a24-b75c-d9aa00e9920b'::uuid, 'Gambia'),  -- Fortune
    ('53a6d17f-a456-5e47-8118-f97ff1d3e9a4'::uuid, 'Gambia'),  -- Gambia Ports
    ('237471ea-76d0-537a-9cea-594470ed6f07'::uuid, 'Gambia'),  -- Greater Tomorrow
    ('dfb1937f-1f50-5439-96b9-d4b8fa3e31e4'::uuid, 'Gambia'),  -- Hart Academy
    ('d8a4f7ad-4383-5d0f-9bc2-db9f2cc75083'::uuid, 'Gambia'),  -- Hawks
    ('a958e66b-7062-5c4d-bfd5-d7a62031b77f'::uuid, 'Gambia'),  -- Kanifing East
    ('8318681d-6134-5000-9a7c-bac127509e97'::uuid, 'Gambia'),  -- Medina United
    ('73e9d413-2548-5fd4-a11a-a59e97228e0d'::uuid, 'Gambia'),  -- Real Banjul
    ('26a66634-d844-5504-b858-ae7e17a5f813'::uuid, 'Gambia'),  -- TMT
    ('6189e5ac-ff76-5ec2-8fd5-8b60da34c467'::uuid, 'Gambia'),  -- Team Rhino
    ('f28321c8-4a19-5b42-a044-01d2236a7a06'::uuid, 'Georgia'),  -- Chikhura
    ('82092233-79a1-553a-9346-e01a38da783e'::uuid, 'Georgia'),  -- FC Gareji 1960
    ('cf0712f7-3af1-54dc-8673-1883ddd9c5fc'::uuid, 'Georgia'),  -- FC Shukura Kobuleti
    ('dc692979-61fa-5b81-9afe-cf04094f9ca0'::uuid, 'Georgia'),  -- FC Telavi
    ('02ee5ceb-abd3-557d-a556-cb3281643489'::uuid, 'Georgia'),  -- Iberia 1999 2
    ('b0f14998-2f45-55a3-91e5-6ef9926ab700'::uuid, 'Georgia'),  -- Kolkheti-1913 Poti
    ('dce6f49e-12eb-58b5-9faa-86f37cc44c71'::uuid, 'Georgia'),  -- Lokomotivi Tbilisi
    ('94cf2aaa-7539-5bcf-9dbe-9872ce668d3d'::uuid, 'Georgia'),  -- Merani
    ('ebbfc678-8015-50a5-b83b-8d9766cc55eb'::uuid, 'Georgia'),  -- Samtredia
    ('d19c1ca8-6a7f-5293-beb4-b85796f94064'::uuid, 'Georgia'),  -- Shturmi
    ('c5c1593e-8a71-5b96-bdd5-be9625de5513'::uuid, 'Georgia'),  -- Sioni Bolnisi
    ('fd9d6bef-26e4-5110-956c-685933caa486'::uuid, 'Germany'),  -- ASC 09 Dortmund
    ('896591b9-de2c-5370-9829-a7b8dc821de2'::uuid, 'Germany'),  -- Aalen
    ('f502dd63-83f9-5b0f-8566-0b9e07d54fb1'::uuid, 'Germany'),  -- Arminia Bielefeld
    ('11b7e783-d9c2-5350-92c8-d6f6195617f4'::uuid, 'Germany'),  -- Augsburg
    ('81ff9e8d-782f-5a49-b7e9-b9b6328687d3'::uuid, 'Germany'),  -- Augsburg
    ('bc9ae17d-f41f-5268-aafa-a14dc9a12a50'::uuid, 'Germany'),  -- B. Monchengladbach
    ('a544998d-d65d-581b-8b5e-7827078930f9'::uuid, 'Germany'),  -- B. Monchengladbach W
    ('5a42586b-f66a-5b7a-b285-99959b3d7dcb'::uuid, 'Germany'),  -- BSG Chemie Leipzig
    ('39fe4254-868e-521c-a492-00e01fd1a53e'::uuid, 'Germany'),  -- Bochum
    ('7e464145-24ac-5d8d-87a1-2451133af495'::uuid, 'Germany'),  -- Bochum
    ('bceb0709-d4ee-5845-b73f-167de94d88f2'::uuid, 'Germany'),  -- Borussia Mönchengladbach II
    ('6aed59dc-fa58-5cbe-9c44-86665963b91c'::uuid, 'Germany'),  -- Braunschweig U23
    ('7c4e87ce-9c59-5ee9-b453-bfba633f6d04'::uuid, 'Germany'),  -- Buderich
    ('4f2ec69a-44a6-5f7d-a3a5-e830f1ed80b5'::uuid, 'Germany'),  -- Burghausen
    ('cbf243ce-961b-5316-bbf1-fb0c2b855093'::uuid, 'Germany'),  -- DJK Vilzing
    ('e3109067-c957-563a-957b-41b886b4be8d'::uuid, 'Germany'),  -- Eintracht Frankfurt
    ('f6d054b4-9cb5-5335-b071-5ed4feaf588d'::uuid, 'Germany'),  -- Eintracht Frankfurt
    ('157a98c8-bea4-5d7b-a8fe-4a0dbaf91606'::uuid, 'Germany'),  -- Elversberg
    ('d96eea69-b8dd-5c41-9564-d31c42f53ec3'::uuid, 'Germany'),  -- FC Viktoria 1889 Berlin
    ('15354109-fe47-54c1-86b7-486292683874'::uuid, 'Germany'),  -- FCA Walldorf
    ('9e9e63e2-c118-5746-93b2-cd285e98c00f'::uuid, 'Germany'),  -- FSV Luckenwalde
    ('206d765e-047f-59d7-bf3f-778846ae3a6a'::uuid, 'Germany'),  -- FSV Zwickau
    ('41c7732e-9244-522f-b2ab-2a686f9f3100'::uuid, 'Germany'),  -- FV Illertissen
    ('73a11511-05d9-5ef7-bc14-9d7e8c73da81'::uuid, 'Germany'),  -- Gievenbeck
    ('7cc2a03d-5545-5449-9ed2-d9a976f5c4f5'::uuid, 'Germany'),  -- Greuther Fürth
    ('32ce41e2-57d7-51b0-a74b-aa9715309360'::uuid, 'Germany'),  -- Hallescher FC
    ('62bb80b9-8517-5088-8210-99b7d447dce3'::uuid, 'Germany'),  -- Hamburger SV
    ('4fe6ce0f-776a-5ad8-8e89-b3d1e873cd77'::uuid, 'Germany'),  -- Hertha BSC
    ('c2ed7a70-439c-5a3b-8a0c-058332041c92'::uuid, 'Germany'),  -- Lübeck
    ('6a2dfe63-849a-588c-81e1-8375601eac6d'::uuid, 'Germany'),  -- MSV Duisburg (W)
    ('c4c0a028-8665-5606-b8c6-0f9508914c01'::uuid, 'Germany'),  -- Mainz
    ('9527a6aa-b2cd-5cde-bc2a-3a9f97ccd133'::uuid, 'Germany'),  -- Mainz 05 II
    ('49912bfd-8394-509f-bbc4-c899af6af077'::uuid, 'Germany'),  -- Meppen
    ('97146343-f46d-5d5d-adb0-57b6990463ca'::uuid, 'Germany'),  -- Meppen (W)
    ('6cc3490b-af39-5c8b-b954-451d43273b60'::uuid, 'Germany'),  -- Oberhausen
    ('b4e3c70e-f4ab-50a4-b77a-a761c7f728bb'::uuid, 'Germany'),  -- Preussen Munster 2
    ('fc21637a-d838-5438-9825-a9abca598185'::uuid, 'Germany'),  -- RW Erfurt
    ('842e32e6-2d74-5b3c-bab7-c0deb074cde2'::uuid, 'Germany'),  -- SC Eltersdorf
    ('47fef5a9-4b93-5ef8-8c8b-1edf6f794949'::uuid, 'Germany'),  -- SC Sand (W)
    ('1d2ea155-4289-5e49-9e66-ee83f79eacd2'::uuid, 'Germany'),  -- SG Barockstadt Fulda Lehnerz
    ('917e4979-1b94-5b7a-8558-86b8430b608e'::uuid, 'Germany'),  -- Sonnenhof Großaspach
    ('9417b47f-5200-506e-8659-90f8e328838c'::uuid, 'Germany'),  -- SpVgg Bayreuth
    ('984e4e11-5269-5c73-a52e-04e149c206ba'::uuid, 'Germany'),  -- TSV Aubstadt
    ('64a46cdc-9543-5462-8c88-a0e4b5c85311'::uuid, 'Germany'),  -- TSV Buchbach
    ('b5e114e5-3d81-54cb-b7ba-f0b5cf48bc5e'::uuid, 'Germany'),  -- TSV Havelse
    ('f1d40c91-e1cf-57d1-8454-5ac0f3ac6860'::uuid, 'Germany'),  -- TSV Landsberg
    ('ef1a2c13-a0a8-5cfd-899f-8e17df649efb'::uuid, 'Germany'),  -- TSV Schwaben Augsburg
    ('0d571d5c-7598-5f92-881a-fe9e56221b32'::uuid, 'Germany'),  -- Union Berlin
    ('6a30cc98-7907-5970-837e-0dfc17d86b86'::uuid, 'Germany'),  -- Union Berlin
    ('fa080859-76e7-5605-8426-a8fa1df664ee'::uuid, 'Germany'),  -- Union Berlin
    ('8fd0061c-0acc-5fa0-a431-8fd1a4f6b94e'::uuid, 'Germany'),  -- VSG Altglienicke
    ('62c26eee-bec9-57f8-874f-c2bbf4a6b845'::uuid, 'Germany'),  -- Verl II
    ('43a70836-361a-5672-8146-07df556f16f6'::uuid, 'Germany'),  -- VfB Hilden
    ('ae890d18-ac1e-557d-8e14-f6bfa5a3e3f7'::uuid, 'Germany'),  -- Wattenscheid
    ('3b5e859b-65c4-5dd8-8c7f-5389aca49968'::uuid, 'Germany'),  -- Westfalia Rhynern
    ('a65c8063-1d3f-5e02-b531-81071960bf5e'::uuid, 'Germany'),  -- Wiedenbruck
    ('0904b780-63d9-58a3-85cc-2c952fbd5a4c'::uuid, 'Germany'),  -- Wurzburger Kickers
    ('7c314b50-d14c-55e0-a873-a3fb9eaba718'::uuid, 'Ghana'),  -- All Blacks
    ('05474040-94a5-5117-ae81-434e230ca45b'::uuid, 'Ghana'),  -- Bofoakwa Tano
    ('1d1927f4-a910-537d-addd-2ffd01df2b3d'::uuid, 'Ghana'),  -- Ebusua Dwarfs
    ('d6ca01c8-074f-5ee7-a7d4-de5ae7ff32fb'::uuid, 'Ghana'),  -- Eleven Wonders
    ('1e30ac92-fd30-506d-a90b-b63a7611a4e0'::uuid, 'Ghana'),  -- Elmina Sharks
    ('44e1f880-b90b-57f6-8c2c-7c524a45f347'::uuid, 'Ghana'),  -- Future Stars
    ('0cae99c4-2f33-5ddb-967f-b8b06e36efb1'::uuid, 'Ghana'),  -- Great Olympics
    ('4c7e30ec-6a72-5cb8-8aa7-ef80fdcee1bf'::uuid, 'Ghana'),  -- Hohoe United
    ('d7ef86af-cca3-5830-87ba-d2516220e0b2'::uuid, 'Ghana'),  -- Inter Allies FC
    ('45dc5521-95ec-5f61-8b8e-251e91c3a17c'::uuid, 'Ghana'),  -- King Faisal
    ('414d2100-e753-539a-8ff2-f40143944d67'::uuid, 'Ghana'),  -- Kotoku Royals
    ('dd04fe8c-2048-5073-b0cd-707479f605c5'::uuid, 'Ghana'),  -- Liberty Professionals
    ('4d0b1e7b-50a4-5c19-b29f-7f95ba95af25'::uuid, 'Ghana'),  -- Real Tamale
    ('838c216c-72d7-53ff-91a7-c7b035a0752c'::uuid, 'Ghana'),  -- Tamale City
    ('595d4870-849f-5a21-8735-9183ba34df07'::uuid, 'Ghana'),  -- WAFA
    ('8f11fe0d-ea86-5d6f-925c-d212436e9eb9'::uuid, 'Greece'),  -- AEK Athens FC W
    ('b6274ada-c007-55a4-808c-2d6393e1ebd8'::uuid, 'Greece'),  -- Asteras Tripolis W
    ('e2c5762c-899b-547e-8af1-c7f36e9b28d9'::uuid, 'Greece'),  -- Doxa Dramas
    ('b810291d-892e-5801-9b1e-cb358f49ce55'::uuid, 'Greece'),  -- Kifisia W
    ('11e5a9fd-027c-5576-85ea-7c1d930b5413'::uuid, 'Greece'),  -- OFI Crete W
    ('e6fe311b-2fad-5da6-a7de-a8cee5d46024'::uuid, 'Greece'),  -- Odysseas Moschato W
    ('29171e15-4e5d-5076-8eb9-424627ccec38'::uuid, 'Greece'),  -- PAOK Thessaloniki
    ('3afa29f0-dacf-5b91-ab26-3ebaac57cf16'::uuid, 'Greece'),  -- PAOK W
    ('9d478947-ef2b-5f28-9cc4-751decb1fbe2'::uuid, 'Greece'),  -- Panathinaikos W
    ('e111c5e8-0742-5ce0-9715-ae23fa383d00'::uuid, 'Greece'),  -- Paraskevi W
    ('d6fcbde2-6868-5ce1-8f98-03aa6e6f0760'::uuid, 'Greece'),  -- Pyrgos W
    ('c5c432e5-5177-5888-9762-3729a942b6a5'::uuid, 'Greece'),  -- REA W
    ('700c51ca-dadc-51e5-aa93-f95cd365626c'::uuid, 'Greece'),  -- Seirines Grevenon W
    ('f2581b36-e8e4-5e1f-96bf-8a69d7bf437c'::uuid, 'Greece'),  -- Thiva F.C.
    ('90f8fa27-f585-56b3-862f-ba6b6d243597'::uuid, 'Greece'),  -- Volos W
    ('c13dac5c-3b82-5d8c-8320-9d3eeae36f78'::uuid, 'Hong Kong'),  -- Eastern AA U22
    ('33dbe7ad-1fa3-55fd-999f-914ae9e4aa2e'::uuid, 'Hong Kong'),  -- Hong Kong Rangers U22
    ('a8600267-cd93-5473-923d-32ee617c193b'::uuid, 'Hong Kong'),  -- Kitchee U22
    ('e259a275-cb03-5b8e-85fd-d55354173ae0'::uuid, 'Hong Kong'),  -- North District U22
    ('f77a7a94-8fe1-5e01-ba71-665e51b8357d'::uuid, 'Hong Kong'),  -- Tai Po U22
    ('0a1e9781-a5c2-539b-b082-ad783264b171'::uuid, 'Hungary'),  -- Aqvital FC Csákvár
    ('e7f20ed0-fb21-57fa-89eb-fcfd16863d5d'::uuid, 'Hungary'),  -- BVSC Zugló
    ('5c859a0f-0394-5acb-8f2e-6ddf49d30ef9'::uuid, 'Hungary'),  -- Budafoki MTE
    ('3cb6c1bb-0aaf-5f11-88db-111d53cc6734'::uuid, 'Hungary'),  -- Békéscsaba
    ('45836ba6-df2e-5448-902a-53c8251d2273'::uuid, 'Hungary'),  -- Karcagi SE
    ('6441c1f2-448f-5d8d-af4f-ab9258b7f0d1'::uuid, 'Hungary'),  -- Kispest Honvéd
    ('53395d41-d87e-55df-8ac2-e576b622130d'::uuid, 'Hungary'),  -- Kisvárda
    ('22428ddc-0c7f-5131-8314-ef1aaae0b85a'::uuid, 'Hungary'),  -- Mezőkövesd SE
    ('5d6fb209-c794-5044-8578-f4fb89c2cd1d'::uuid, 'Hungary'),  -- Nagykanizsa
    ('3b14429e-00e4-57b5-bb8a-a04c7412f4db'::uuid, 'Hungary'),  -- Szeged-Csanád Grosics Akademia
    ('eb396460-fa45-50d9-bb06-612c43a33250'::uuid, 'Hungary'),  -- Vasas Budapest
    ('743b5f42-cbc8-52b5-9477-1ab9e10cb2f3'::uuid, 'Iceland'),  -- Breidablik
    ('f0a532c7-ddfc-5de3-8024-f9cde0ca2157'::uuid, 'Iceland'),  -- Breiðablik
    ('e3a7a595-71f7-5a23-aa10-bbe4b43d019f'::uuid, 'Iceland'),  -- FH
    ('49f431e6-c34b-5846-8a29-17b3120bf36f'::uuid, 'Iceland'),  -- FH Hafnarfjörður
    ('82ddadd4-e35c-5f1b-b3c4-97552085f367'::uuid, 'Iceland'),  -- Fjolnir
    ('2085145a-5920-5f5d-85d4-4dcdb608a5ab'::uuid, 'Iceland'),  -- Fram
    ('bbcd1dee-824e-5e5c-a5f7-2610786a06de'::uuid, 'Iceland'),  -- Fram
    ('80e00005-2e76-5d30-8126-65c5207150fd'::uuid, 'Iceland'),  -- KA
    ('39415ea4-fb2d-58d3-8f4f-7cf9f72ddde0'::uuid, 'Iceland'),  -- KA Akureyri
    ('95e2c54a-aa19-5db6-bfe9-de32a7d06526'::uuid, 'Iceland'),  -- KR
    ('50c2bd86-e565-5e37-bd72-0f4c96e168e5'::uuid, 'Iceland'),  -- KR Reykjavík
    ('12dce32a-0a32-56bc-9376-425730d4c57a'::uuid, 'Iceland'),  -- Keflavík
    ('7f7ca23a-f388-552b-952e-c704445ed66e'::uuid, 'Iceland'),  -- Keflavík
    ('3c605cfb-60fb-5f6a-bf54-61902f9577ce'::uuid, 'Iceland'),  -- Stjarnan
    ('60453035-6220-5537-aa7e-cdc15eceb08c'::uuid, 'Iceland'),  -- Stjarnan
    ('f352fb84-e768-575c-a7cc-cf06fc99a555'::uuid, 'Iceland'),  -- Throttur (Ice)
    ('03cb6985-5a9e-5f63-8919-d37be8ed7d9b'::uuid, 'Iceland'),  -- Thór
    ('8aef356e-ae90-5042-acc6-2773b4c7970b'::uuid, 'Iceland'),  -- Thór Akureyri
    ('38ccc0ef-ae16-5e45-bb96-720c7cd8cb6d'::uuid, 'Iceland'),  -- Valur
    ('6fa2f2a5-a1d9-551e-9904-6c3da26f5c88'::uuid, 'Iceland'),  -- Valur
    ('9f16ddcc-1542-57f4-8e6c-272c9d61a883'::uuid, 'Iceland'),  -- Vikingur Reykjavik (Ice)
    ('b17c27d0-75b3-52e9-b912-e57a06bb903c'::uuid, 'Iceland'),  -- Víkingur Reykjavík
    ('299e72d6-3fc4-5057-99a3-9d6fff86de91'::uuid, 'Iceland'),  -- ÍBV
    ('ddf8e2db-b978-5b06-8043-316b6d361fe9'::uuid, 'Iceland'),  -- ÍBV Vestmannaeyjar
    ('ee183760-225a-5434-937b-9b461173a183'::uuid, 'India'),  -- CD Salgaocar
    ('7e1f0c21-2e2c-5f86-8cd5-cc716b823032'::uuid, 'India'),  -- East Bengal
    ('85a51647-9d11-5bf8-a810-9770a5f534cb'::uuid, 'India'),  -- East Bengal FC
    ('b354eeaf-bf72-5e56-a1f1-b76a8dc28d58'::uuid, 'India'),  -- East Bengal FC
    ('00f419ea-9db0-5d70-953e-ca84a1890110'::uuid, 'India'),  -- East Bengal W
    ('ff538126-aaf3-5198-9830-08ec7330c3d2'::uuid, 'India'),  -- Garhwal Heroes
    ('9b508218-5a57-5217-8239-f666c602ca9a'::uuid, 'India'),  -- Garhwal United W
    ('4fb9177f-5aa6-57ef-8f4c-50bf7d128f9a'::uuid, 'India'),  -- Godavari
    ('fb5cdef9-27af-51f3-b27c-cb7b646e69c0'::uuid, 'India'),  -- Gokulam Kerala W
    ('66cf5b19-e75a-5e56-8c64-62f366af6f21'::uuid, 'India'),  -- HOPS W
    ('ff7fa9bc-e498-5c1f-94f4-ef2e5d87e62f'::uuid, 'India'),  -- Juba Sangha W
    ('edecdfa2-67f3-501b-9cad-90886b843c4a'::uuid, 'India'),  -- Kickstart
    ('ff557a7e-3785-5701-98fd-ce0520878596'::uuid, 'India'),  -- Kickstart W
    ('4c894a15-60e7-5a3c-9bc7-2ccc51b99473'::uuid, 'India'),  -- Mohun Bagan
    ('bef5b02d-5e3a-5ba4-8bcc-683c660c5cab'::uuid, 'India'),  -- Mohun Bagan SG
    ('d09d11de-eb83-5b72-ae01-b4f7e5332bbc'::uuid, 'India'),  -- Neroca FC
    ('1ddb1198-6c3f-503d-9cf8-5e02070a4917'::uuid, 'India'),  -- Nita FA W
    ('1ee24f7f-c0dc-50d5-9bb5-0fe7a2a8f4fe'::uuid, 'India'),  -- Nongkseh
    ('bdda600e-2208-525e-af71-21fe80fba2c7'::uuid, 'India'),  -- Sethu W
    ('80bfc122-09e8-5cc2-ab13-268ae6a161a8'::uuid, 'Indonesia'),  -- Persela Lamongan
    ('e67b68b0-2633-583e-8d30-07bb04c5952a'::uuid, 'Indonesia'),  -- Persikabo 1973
    ('281670d5-1f0a-5a41-a54c-b03f0c4bbec6'::uuid, 'Indonesia'),  -- Persipura Jayapura
    ('753c1b9d-0b8f-5ab2-ae14-3d24ff6601c6'::uuid, 'Indonesia'),  -- Persiraja Aceh
    ('d7a888fb-0d96-521c-bbd5-213390cb3fa5'::uuid, 'Indonesia'),  -- RANS Nusantara
    ('e5716954-abe7-59ab-a5e5-750a23d56800'::uuid, 'Iran'),  -- Baadraan Tehran
    ('64f64f0b-58f0-52c0-9bf3-46a4157a4e4c'::uuid, 'Iran'),  -- Esteghlal F.C.
    ('58083b2f-8b93-588d-ad9a-a4a36eb80d42'::uuid, 'Iran'),  -- FC Vista Turbine
    ('06c0f2e4-dbcf-5978-87fd-95df251046f0'::uuid, 'Iran'),  -- Foolad Khuzestan B
    ('98ad6d73-4750-5af2-aaea-89137ea0faa4'::uuid, 'Iran'),  -- Gol Reyhan Alborz
    ('d1dda220-8b52-5781-acc5-c2b1db93644f'::uuid, 'Iran'),  -- Machine Sazi FC
    ('afed9297-94b8-5743-b879-71079480734c'::uuid, 'Iran'),  -- Navad Urmia
    ('565ccb96-ea11-5f53-a563-c9eaa0defa7d'::uuid, 'Iran'),  -- Omid Vahdat Khorasan
    ('473f588d-f25d-5789-a617-63159080433d'::uuid, 'Iran'),  -- Qashqai
    ('354ebe0e-8396-5279-a818-f2db680a6c30'::uuid, 'Iran'),  -- Rayka Babol
    ('e331d0c9-72d5-5784-b038-c21e9e0e62a5'::uuid, 'Iran'),  -- Shahin
    ('06b9d603-25fd-5623-a560-94c1b80e4b13'::uuid, 'Iran'),  -- Shahin Bandar Ameri
    ('9c8be199-1ae6-579a-b591-c4fe2cc825d4'::uuid, 'Iran'),  -- Shahr Khodrou FC
    ('a5277414-d332-5ee5-8dcd-4d284b5e2911'::uuid, 'Iran'),  -- Shahrdari Nowshahr
    ('761100a6-a5a7-52d2-8485-2e781f69e9f2'::uuid, 'Iraq'),  -- Al Shorta
    ('bea23601-6573-56d4-8af5-a72c42de5312'::uuid, 'Ireland'),  -- Athlone Town (W)
    ('d6774ed8-9904-5998-8c22-3a1bff282c6c'::uuid, 'Ireland'),  -- Avondale United
    ('a3ce1f1e-1bee-5407-9b93-a3816f0ce32a'::uuid, 'Ireland'),  -- Ayrfield United
    ('3fdf84a6-19ab-5e7e-a5ef-156a3fcfde88'::uuid, 'Ireland'),  -- Baldoyle United
    ('6dfafe0c-f4bf-5010-88fc-4d281c968679'::uuid, 'Ireland'),  -- Ballyfermot United
    ('6edf6d3d-de4f-587f-b2c7-df9c03c69aaf'::uuid, 'Ireland'),  -- Bangor Celtic
    ('ca8d5222-16ad-587d-af93-58e0cbf959ee'::uuid, 'Ireland'),  -- Bluebell United
    ('62196063-c8f1-5f2c-a6d7-05d3e3ddfbe3'::uuid, 'Ireland'),  -- Bohemians (W)
    ('d910d8ba-41ee-5107-b8f2-b396bf2b58df'::uuid, 'Ireland'),  -- Bonagee United
    ('3752606a-6daa-5978-93e4-49174f5e5a1a'::uuid, 'Ireland'),  -- Cabinteely
    ('8c5f4cc2-d123-558d-8eae-c009cad41280'::uuid, 'Ireland'),  -- Carrigaline United
    ('9d73f391-1c0d-58b0-a92e-8187a8b48654'::uuid, 'Ireland'),  -- Castlebar Celtic
    ('67f20956-3f43-572b-a656-794d776236f7'::uuid, 'Ireland'),  -- Cobh Wanderers
    ('e40ed21e-81aa-5cbb-90e7-d78918833f1a'::uuid, 'Ireland'),  -- Cockhill Celtic
    ('1aa4ecd4-3300-5584-95cc-1def084bedb9'::uuid, 'Ireland'),  -- College Corinthians
    ('4155d4d2-f8a4-55d4-9b0a-1668f786b955'::uuid, 'Ireland'),  -- Collinstown
    ('9dc3dc8f-5860-5aec-a600-be301021462f'::uuid, 'Ireland'),  -- Cork City (W)
    ('45c482aa-4a57-5bf7-bf26-0405287eb50c'::uuid, 'Ireland'),  -- Crumlin United
    ('880a4ae1-e70b-5b09-80a8-48dce747d0e4'::uuid, 'Ireland'),  -- DLR Waves (W)
    ('bc0ab4c2-672f-5b49-a8d6-e1840344e97b'::uuid, 'Ireland'),  -- Douglas Hall
    ('31374f39-7688-560d-b93d-45a970d19767'::uuid, 'Ireland'),  -- Dundalk
    ('ab52d5f9-a916-53bc-b1e6-18eb5d913c0d'::uuid, 'Ireland'),  -- Fairview
    ('119f3aaa-2ee5-52aa-a7ad-a486a4720f03'::uuid, 'Ireland'),  -- Fanad United
    ('6078cc7b-d271-51df-8fe0-324c372c7668'::uuid, 'Ireland'),  -- Galway United (W)
    ('91de863f-0d3d-5aa3-8769-f546640b7fef'::uuid, 'Ireland'),  -- Glebe North
    ('a4c6ff4c-66ff-533f-8859-21b431adb410'::uuid, 'Ireland'),  -- Janesboro
    ('8d73305e-770f-570c-a440-e2e94124d0ef'::uuid, 'Ireland'),  -- Kilbarrack United
    ('9cee5f89-59c0-5818-8bb3-637797360cab'::uuid, 'Ireland'),  -- Kilnamanagh
    ('ad034f5d-0d2e-58c1-ba23-050e28caeee3'::uuid, 'Ireland'),  -- Leeds
    ('cd66b9f3-c99e-5aa5-bf68-f155615aceca'::uuid, 'Ireland'),  -- Leicester Celtic
    ('2c75b81d-a128-556a-927d-029ca919034a'::uuid, 'Ireland'),  -- Liffey Wanderers
    ('d980f274-0790-5824-9d6c-b4d56bd8dc40'::uuid, 'Ireland'),  -- Mayfield United
    ('b12412fd-32e2-547c-9871-47fd7aa12b3c'::uuid, 'Ireland'),  -- Midleton
    ('f8b9fa4d-b008-5a7c-8a53-296d6763e893'::uuid, 'Ireland'),  -- North End United
    ('c1425602-64ca-573a-b097-5cbaa531e6cf'::uuid, 'Ireland'),  -- Oliver Bond Celtic
    ('2ee01c34-c93a-5aec-8b75-a73c298aafed'::uuid, 'Ireland'),  -- Peamount United (W)
    ('af170864-9118-5386-b189-c9dd3c6be6ed'::uuid, 'Ireland'),  -- Pike Rovers
    ('8846ee29-92de-51b7-9b9b-71b23189cb01'::uuid, 'Ireland'),  -- Ringmahon Rangers
    ('046a1ca4-5140-56b0-ad5f-238470b13d0f'::uuid, 'Ireland'),  -- River Valley Rangers
    ('daad7b64-1070-59f4-9a34-cbf1be29e8ec'::uuid, 'Ireland'),  -- Salthill Devon
    ('24ba3627-2374-5d81-b753-6adaa7e70da4'::uuid, 'Ireland'),  -- Shamrock Rovers (W)
    ('2980ad61-b2c3-5780-82b4-27de4278238b'::uuid, 'Ireland'),  -- Shelbourne (W)
    ('a7b64e11-4066-55e3-b871-5f79599e22f6'::uuid, 'Ireland'),  -- Sligo Rovers (W)
    ('9dc24232-b633-5343-8529-c210af678736'::uuid, 'Ireland'),  -- St Francis
    ('001a8e70-0882-511a-960b-4fa08e10abb6'::uuid, 'Ireland'),  -- St Mochta's
    ('822a668b-de74-5159-a80c-a3165f6d18a4'::uuid, 'Ireland'),  -- St. Kevin's Boys
    ('83a13e5f-0f09-55c9-beda-b25a4a071720'::uuid, 'Ireland'),  -- Tolka Rovers
    ('745f7abe-13c1-5c24-b271-dd7600a60eb7'::uuid, 'Ireland'),  -- Treaty United (W)
    ('a4be2997-6a83-57c3-97e9-d1298f927710'::uuid, 'Ireland'),  -- UCC
    ('39682aef-6bb8-549f-869b-7b856934eabb'::uuid, 'Ireland'),  -- Usher Celtic
    ('5d14d84f-0d95-5282-b309-41d6c1c9eefd'::uuid, 'Ireland'),  -- Waterford (W)
    ('a18a3fd5-e343-5360-a07a-01001ceb4f73'::uuid, 'Ireland'),  -- Wayside Celtic
    ('05994d78-e320-5fbe-b749-521924396b3a'::uuid, 'Ireland'),  -- Wexford (W)
    ('e8ef8a80-27aa-5b7d-955d-56a99b3a7519'::uuid, 'Ireland'),  -- Wilton United
    ('6f884bfa-9133-5e1d-9656-05fbb20fe295'::uuid, 'Israel'),  -- Hapoel Jerusalem FC
    ('cbd8de68-3adf-540d-bea6-8d874f329041'::uuid, 'Israel'),  -- Maccabi Haifa
    ('99993a22-e64c-578b-96b4-885cd982f5ef'::uuid, 'Italy'),  -- A.C.D. Nardo
    ('bc8c629c-b193-5a0b-b99d-4e17e632cc3e'::uuid, 'Italy'),  -- AC Milan
    ('911412f0-4d03-5710-8f1d-1f3147c6f6c9'::uuid, 'Italy'),  -- AC Milan U23
    ('adc86b02-0db7-598b-9817-1a03d40c0dda'::uuid, 'Italy'),  -- Altamura
    ('cb7681d0-9dc6-544e-be0c-35c8a5210cc1'::uuid, 'Italy'),  -- Arezzo W
    ('0f40b99f-ebd3-5dd2-b845-4ac060cbf616'::uuid, 'Italy'),  -- Atalanta U23
    ('d9f73634-2f25-5a36-ac9c-e1ef432e43ce'::uuid, 'Italy'),  -- Atalanta U23
    ('6592841d-5691-508a-aeff-71061e367466'::uuid, 'Italy'),  -- Audace Cerignola
    ('b11b9d03-7f1d-5bbb-bfd2-4e2da02ff715'::uuid, 'Italy'),  -- Barletta
    ('c891f89a-67ea-5d49-aba2-9c6ca31de4ac'::uuid, 'Italy'),  -- Bologna W
    ('84e3435e-eb7d-5be8-adab-d6aea4ae0e87'::uuid, 'Italy'),  -- Brescia W
    ('6615abb7-7a35-5470-bda0-9a0191d6a50a'::uuid, 'Italy'),  -- Casertana
    ('c4644322-0798-5f16-be2c-b8ab24fe762c'::uuid, 'Italy'),  -- Catania
    ('0ad09204-0e8e-596c-8cbb-b11e3765cab2'::uuid, 'Italy'),  -- Catania W
    ('09161e92-65a1-596b-b6bd-69efe9bdc770'::uuid, 'Italy'),  -- Cavese
    ('a66b1b9a-edc8-58a1-8b9a-426a1ef9f44b'::uuid, 'Italy'),  -- Cesena W
    ('656acdb1-7558-5ba6-98be-74f199fa7327'::uuid, 'Italy'),  -- Como
    ('c90c8e17-ba63-5c8c-963a-96aa5acc5d80'::uuid, 'Italy'),  -- Fiorentina
    ('9627a95b-0aca-54b3-af5a-314a986ecc43'::uuid, 'Italy'),  -- Foggia
    ('ee535ab3-679b-5d32-9d90-f81c878db3cb'::uuid, 'Italy'),  -- Frosinone
    ('e37f0be5-f342-5911-9469-c734a75421f1'::uuid, 'Italy'),  -- Frosinone W
    ('a35f1903-cf31-5a12-8ffc-bc683388120f'::uuid, 'Italy'),  -- Genoa
    ('fd9d66ea-029d-5714-8d67-abb139ee8a5d'::uuid, 'Italy'),  -- Genoa W
    ('dd3b340d-6e5d-504b-916e-89f7d856f286'::uuid, 'Italy'),  -- Giugliano
    ('399917ad-7e28-5a2d-96cf-05f8c988bd61'::uuid, 'Italy'),  -- Inter U23
    ('698716a4-b28e-58d6-836d-adc90631562b'::uuid, 'Italy'),  -- Juventus Next Gen
    ('701851a6-ec73-55c2-bcb9-0542fb9fac87'::uuid, 'Italy'),  -- LR Vicenza
    ('fe952389-46d6-5fb4-8d35-59f0119ea194'::uuid, 'Italy'),  -- LR Vicenza
    ('bf87d13d-af3e-58d4-b5d6-647f54c82cbd'::uuid, 'Italy'),  -- Lazio
    ('4340d092-1682-5dd1-aadf-32bb22ecc4ff'::uuid, 'Italy'),  -- Lumezzane W
    ('6b26f3c3-44b4-50e9-8744-7bbc3eb11a3b'::uuid, 'Italy'),  -- Moncalieri W
    ('e01bb59f-bd64-5900-a8e9-46e9ad6ce802'::uuid, 'Italy'),  -- Monopoli
    ('7e6b561d-26ff-5464-9b7f-8b7b2e581ddf'::uuid, 'Italy'),  -- Monterosi
    ('e7bfa11e-1cd6-5288-a41b-f1bb9cfbda34'::uuid, 'Italy'),  -- Monza
    ('36501b79-4410-5e24-af01-a5f8c14116dd'::uuid, 'Italy'),  -- Picerno
    ('c015dca5-7462-5b65-a39a-c8e79d875aab'::uuid, 'Italy'),  -- Potenza
    ('15512080-550b-50df-8ced-60960b369fe2'::uuid, 'Italy'),  -- RES Roma W
    ('7be3abc7-81b0-5341-b578-80a2e80d2238'::uuid, 'Italy'),  -- Roma
    ('001a3914-b9f4-5a73-aca0-7585dd62917e'::uuid, 'Italy'),  -- Sorrento
    ('2f4a66ac-e3ab-54b8-a7e2-98c2b9f77a0f'::uuid, 'Italy'),  -- Torino
    ('ada2a209-4d08-52b5-8ca2-866339a4bda8'::uuid, 'Italy'),  -- Udinese
    ('e6b159a4-048b-59cf-9cb4-567439c446af'::uuid, 'Italy'),  -- Udinese
    ('6202e071-9310-513b-855a-b8510aaf5e99'::uuid, 'Italy'),  -- Venezia
    ('81edab59-f1e5-5c84-beb5-ae1d24701fec'::uuid, 'Italy'),  -- Venezia W
    ('9a6b9b1a-1cfa-57ee-b280-d9c279d4e3de'::uuid, 'Italy'),  -- Verona W
    ('309d11fc-83b0-51b4-9e88-04e5d0d771cc'::uuid, 'Italy'),  -- Vicenza
    ('eeb7006f-9428-5bde-80a8-d94b19b73488'::uuid, 'Italy'),  -- Vicenza
    ('e09bb0b4-573c-522d-97fa-b6ed4e32945c'::uuid, 'Italy'),  -- Vicenza W
    ('6ea7fb15-2762-5c0b-a08a-c1a13bc90467'::uuid, 'Japan'),  -- AC Nagano Parceiro Ladies
    ('306bd24c-20cc-55f2-b88f-25b6dce3bfa2'::uuid, 'Japan'),  -- AS Elfen Saitama
    ('a9ab8ae5-315e-5199-a53b-23dc9af64a8d'::uuid, 'Japan'),  -- Albirex Niigata Ladies
    ('87c179dd-47b6-5e36-825f-586e895a7be2'::uuid, 'Japan'),  -- C-Osaka W
    ('39493dad-7fb7-5c6f-8d9c-b371e5b66eea'::uuid, 'Japan'),  -- Cerezo Osaka Sakai
    ('e846099c-ecf9-5cb0-a29b-d370776800f7'::uuid, 'Japan'),  -- Cerezo Osaka U23
    ('07b69d6f-9456-55d1-b0a4-a2af2987794e'::uuid, 'Japan'),  -- FC Tokyo U23
    ('690db854-2ecf-55a6-8bdd-6e6a97f62618'::uuid, 'Japan'),  -- Gamba Osaka U23
    ('8dafd9b8-5b5e-5ca1-b40f-f02e345ba022'::uuid, 'Japan'),  -- INAC Kobe Leonessa
    ('bbdecce9-9651-52ef-89e2-b1acadf6bb1b'::uuid, 'Japan'),  -- Mynavi Sendai Ladies
    ('205267b2-cc12-5c66-bc4b-e831f3b3d822'::uuid, 'Japan'),  -- NGU Nagoya W
    ('72043dcf-9006-55b6-9447-34d96acc44df'::uuid, 'Japan'),  -- NTV Tokyo Verdy Beleza
    ('81072869-b38a-5c2e-84a1-3b29d57a9578'::uuid, 'Japan'),  -- Nojima Stella
    ('83b01a9e-ff00-5622-9072-18c87754308f'::uuid, 'Japan'),  -- Okayama Yunogo W
    ('75c6f5eb-7a51-54b2-b83e-123a6c01d8b2'::uuid, 'Japan'),  -- Omiya Ardija Ventus
    ('ee8d884f-17f4-56d8-8c12-af5117b7064f'::uuid, 'Japan'),  -- Reilac Shiga
    ('b6b2072d-d992-59b1-9ee0-6d8ad35446a8'::uuid, 'Japan'),  -- Sanfrecce Hiroshima Regina
    ('c75246f5-153e-5934-ac94-f19ba41bc302'::uuid, 'Japan'),  -- Shizuoka Sangyo W
    ('7753fb27-a847-5c1c-aefc-1d76e6cd735d'::uuid, 'Japan'),  -- Thespa Gunma
    ('7d2f6abf-3fb2-5a53-a247-2d5dc3fb8fba'::uuid, 'Japan'),  -- Urawa Ladies
    ('7a1d8076-f273-5493-86be-97bb428bfbe1'::uuid, 'Japan'),  -- Yamanashi Gakuin W
    ('0becae30-aeae-5dad-84c8-2250e9e4d09f'::uuid, 'Jordan'),  -- Hay Al Amir
    ('0a0de9fb-b0c5-587b-b65e-59ec4d620f88'::uuid, 'Kazakhstan'),  -- FC Altai Oskemen
    ('e734a270-a2d0-5a63-ad8a-abff2e1a1f03'::uuid, 'Kazakhstan'),  -- FC Kyzylzhar Petropavlovsk
    ('de658cd3-cec3-5a28-9630-b096ca1858ee'::uuid, 'Kazakhstan'),  -- Kaisar Kyzylorda
    ('988b2dc2-9839-52f9-badc-e220ca0b1808'::uuid, 'Kazakhstan'),  -- Kaspiy Aktau
    ('db3b055f-900c-5891-a708-e0481f448d65'::uuid, 'Kazakhstan'),  -- Ordabasy Shymkent
    ('2d20c29a-39ee-533b-a2cf-7b357c810fcc'::uuid, 'Kazakhstan'),  -- Ulytau
    ('2596367f-b8fc-56aa-9f23-3a3e2b30bf69'::uuid, 'Kazakhstan'),  -- Zhenis
    ('67663c37-0f7c-52c5-a8cc-f37846c98caf'::uuid, 'Kenya'),  -- Kabati
    ('28ece696-03ba-5a8f-8d7d-edebd2e23b74'::uuid, 'Kenya'),  -- Migori
    ('4a21546c-2827-53f3-b730-b44cca84a3e1'::uuid, 'Kenya'),  -- Police FC
    ('7692c9e3-f42e-56e1-8324-ea9a06070c40'::uuid, 'Kosovo'),  -- Istogu 03
    ('4ab78339-297c-59ba-b772-484c540226be'::uuid, 'Kosovo'),  -- KF Rilindja
    ('fd9f8705-bf42-56fc-b0b6-718a72f20ac3'::uuid, 'Kosovo'),  -- KF Ulpiana
    ('8756e60a-5f21-5bb4-a3c4-54f8b5f6c882'::uuid, 'Kosovo'),  -- Sharri
    ('996bb8ac-a9b2-5eba-89b2-60be9b819724'::uuid, 'Kosovo'),  -- TOP Futbolli
    ('a6b8a5cf-9c1a-5416-b19d-b69b251d1283'::uuid, 'Lebanon'),  -- Al Ghazieh
    ('20bd9538-40c8-5e89-b2c7-8fb3836f8129'::uuid, 'Luxembourg'),  -- Avenir Beggen
    ('bad393d6-72ee-5179-9de6-dce426d60690'::uuid, 'Luxembourg'),  -- Berbourg
    ('9a662b30-a5cc-5436-973c-41ea00f278fb'::uuid, 'Luxembourg'),  -- CS Fola Esch
    ('dd601047-c66d-5dd2-8413-c76ce656008f'::uuid, 'Luxembourg'),  -- Echternach
    ('c45c8e35-735d-52c5-9085-472574ce91e5'::uuid, 'Luxembourg'),  -- FC Jeunesse Canach
    ('d95275cf-bf55-5917-90dc-a8a9b5a1f996'::uuid, 'Luxembourg'),  -- FC Luxembourg City
    ('cebfbd94-de77-5dbd-bc0a-0b21c432a737'::uuid, 'Luxembourg'),  -- FC Mamer 32
    ('6894ac63-4d79-5e3c-9c83-10a4813cb5c3'::uuid, 'Luxembourg'),  -- FC Mondercange
    ('4222ebef-0bf3-5a6c-9094-d44fabf82d2f'::uuid, 'Luxembourg'),  -- FC Rodange 91
    ('411a4e16-eb5d-5841-bcab-af00da4fbcac'::uuid, 'Luxembourg'),  -- Lintgen
    ('19505aa9-5d5a-5c99-a3f0-3b26607c788d'::uuid, 'Luxembourg'),  -- Marisca Miersch
    ('8cc120d6-a26e-5313-819c-1ed4d01ab122'::uuid, 'Luxembourg'),  -- SC Bettembourg
    ('2f89c969-7cf2-5834-b421-e9015a504ad7'::uuid, 'Luxembourg'),  -- Schifflange 95
    ('3b484297-07c7-5a34-bd09-ad8b2be364a6'::uuid, 'Luxembourg'),  -- Sp. Bertrange
    ('c0463f62-49c7-59d6-8bf7-5e51e3ea0a66'::uuid, 'Luxembourg'),  -- The Belval Belvaux
    ('102d11ea-3f12-5d96-9049-3207f015f1a0'::uuid, 'Luxembourg'),  -- US Feulen
    ('f4cfeafa-2344-59db-b4ad-ebc0068823aa'::uuid, 'Luxembourg'),  -- Union Titus Pétange
    ('f24794ea-00d0-54f4-b1b3-f24f0df3bb00'::uuid, 'Malta'),  -- Fgura
    ('7b58bc4a-99c7-5fb8-807a-1ad58dbc0f61'::uuid, 'Malta'),  -- Ghajnsielem
    ('d2dcc00a-7c89-50e4-8c71-934f838f5d41'::uuid, 'Malta'),  -- Gudja
    ('7f1fadbd-40ce-57e6-9210-a7f3cab0a5c3'::uuid, 'Malta'),  -- Kercem Ajax
    ('604a2f77-d4a8-55d6-bc58-143580b14cfe'::uuid, 'Malta'),  -- Lija
    ('0d636932-c18c-51a4-b2c3-5b4eddb6d7d2'::uuid, 'Malta'),  -- Mgarr
    ('b6aa56a2-995d-5b67-8c5f-d1d6d89b923c'::uuid, 'Malta'),  -- Pieta
    ('ee13096b-204a-5383-8d19-2f0e79abda4e'::uuid, 'Malta'),  -- Qala Saints
    ('62066d8f-37f7-5684-8d79-cd496cdd58a6'::uuid, 'Malta'),  -- Qormi
    ('7bcd3e51-6294-5ddc-bf16-a01684c6738c'::uuid, 'Malta'),  -- Sannat Lions
    ('91064bb8-3c6b-5133-8bc5-cdf9081bb8f5'::uuid, 'Malta'),  -- Senglea
    ('e02a93ba-4196-55a2-9454-8e1c9fa48463'::uuid, 'Malta'),  -- Swieqi
    ('0b9dfef8-2f2e-52e1-b6b1-1c013a2a62f8'::uuid, 'Malta'),  -- Tarxien
    ('a3d21a10-5382-55b1-ad6b-0cec15b7cb10'::uuid, 'Malta'),  -- Victoria Wanderers
    ('2602f93e-9e62-53cb-88e1-30effc5b800d'::uuid, 'Malta'),  -- Xaghra
    ('5b732a8c-7c6d-5eea-914f-1a6d8b0a37ac'::uuid, 'Martinique'),  -- Assaut
    ('90e05cc3-49a7-56a7-bd57-b046211603bd'::uuid, 'Martinique'),  -- Club Colonial
    ('f5c52310-6d6e-50fe-8207-a888144b2f73'::uuid, 'Martinique'),  -- Club Peleen
    ('1711d049-dfc4-5243-b591-0462445893ca'::uuid, 'Martinique'),  -- Espoir
    ('20ebfa4d-ff60-5442-b974-861edd8a1f00'::uuid, 'Martinique'),  -- Franciscain
    ('6f863c82-1cda-5413-940b-2e8907754ca2'::uuid, 'Martinique'),  -- Golden Lion
    ('f2cf5272-40b2-5fa8-b5fe-ba1f9ce1a59f'::uuid, 'Martinique'),  -- Golden Star
    ('9af77c9c-c97c-5d3a-a703-5b2d4b58eb23'::uuid, 'Martinique'),  -- Inter de Sainte-Anne
    ('a414cbdb-e343-5b2a-8fa8-693b41a58771'::uuid, 'Martinique'),  -- Morne des Esses
    ('2ae93389-c1c9-5b72-b7ef-1ec0e5aafa00'::uuid, 'Martinique'),  -- RC Lorrain
    ('d7145b92-ea96-575e-9f6f-6afc75e625d2'::uuid, 'Martinique'),  -- RC Riviere-Pilote
    ('5d5f5bcd-b180-5b6f-8778-abb9a694f157'::uuid, 'Martinique'),  -- RC Saint Joseph
    ('3398b935-004e-5619-8d0f-f3bc73f71023'::uuid, 'Martinique'),  -- Samaritaine
    ('408885de-3697-58d2-b42a-1435f1935532'::uuid, 'Martinique'),  -- Trenelle
    ('995547c2-7ff8-5d2f-989c-a220b55ec6ee'::uuid, 'Mauritius'),  -- AS Vacoas
    ('324c83f0-188b-513a-9621-17bf4f265767'::uuid, 'Mauritius'),  -- Bolton City
    ('84e60b65-57f9-5a7e-9d45-4230e9d2f0ab'::uuid, 'Mauritius'),  -- Cercle De Joachim
    ('2ccfca96-5182-5a84-b4fc-c4c94cd768f7'::uuid, 'Mauritius'),  -- Chebel Citizens
    ('9a2ebc12-e54c-54ea-95bd-bd9ee03a794b'::uuid, 'Mauritius'),  -- Grande Riviere
    ('e0e52f12-5cee-530b-b95d-df443f8fe975'::uuid, 'Mauritius'),  -- La Cure Waves
    ('bf5d24d1-cb35-5948-aaa3-8f097ce156b6'::uuid, 'Mauritius'),  -- Pamplemousses
    ('4ca6d540-e731-5f7e-8bc6-488d94d39d1c'::uuid, 'Mauritius'),  -- Petite Riviere
    ('a95bff41-9660-503b-a03a-cff8bf9d0c52'::uuid, 'Mauritius'),  -- Port Louis
    ('ac171d1a-c90e-5c04-8167-d247b665fb46'::uuid, 'Mauritius'),  -- Riviere Du Rempart
    ('d119a980-d3e7-554c-a344-2a31d079edf0'::uuid, 'Mexico'),  -- Chivas
    ('b904875c-1145-59ae-bcf1-b9f6e89ca16c'::uuid, 'Mexico'),  -- Correcaminos de la UAT
    ('a98c4e5a-2bba-59d7-9b07-14522fa93c24'::uuid, 'Mexico'),  -- Cruz Azul Hidalgo
    ('0158ee30-1426-5523-9536-172d9ac63efb'::uuid, 'Mexico'),  -- Dorados
    ('d74ed184-d30a-5aab-884c-8032786fdad9'::uuid, 'Mexico'),  -- Jaiba Brava del Tampico-Madero
    ('74a92288-3b62-5565-b4b4-1cfa6738cbee'::uuid, 'Mexico'),  -- Mineros de Zacatecas
    ('75ee011a-7379-5e83-ba4e-b9f75e658980'::uuid, 'Mexico'),  -- Tepatitlán FC
    ('71f929ce-012d-5542-b01b-16804aca8946'::uuid, 'Moldova'),  -- Balti
    ('59778869-9f52-5429-8c2d-066b01355981'::uuid, 'Moldova'),  -- Dacia Buiucani
    ('525d4829-52a1-5149-a40d-562525752720'::uuid, 'Moldova'),  -- Milsami
    ('0271e7d2-893a-5fae-830b-bb9f0cae7fec'::uuid, 'Moldova'),  -- Petrocub
    ('2f7e565d-1b4c-5cda-b02c-5b4752e2c67a'::uuid, 'Moldova'),  -- Politehnica UTM
    ('4fc3ea28-a463-51ed-bce5-e9225919f772'::uuid, 'Moldova'),  -- Real Sireti
    ('e8ef510a-5600-59f6-bab0-4f86c9e64074'::uuid, 'Moldova'),  -- Sheriff Tiraspol
    ('335ca9d7-dadd-5b6b-9199-242a21c2d270'::uuid, 'Moldova'),  -- Zimbru Chisinau
    ('b0303ab9-f425-5f22-ac1b-cfdc6feafdf1'::uuid, 'Montenegro'),  -- Berane
    ('54620599-463f-529d-a8ef-6991a031dc54'::uuid, 'Montenegro'),  -- FK Iskra
    ('bda911b9-a3f3-51fd-b63a-37d8ee1f9243'::uuid, 'Montenegro'),  -- FK Podgorica
    ('1f47254d-9928-5356-a13f-9f9ab4376ed9'::uuid, 'Montenegro'),  -- Grbalj
    ('56118f0f-40a0-5b36-97f2-22adff6e03db'::uuid, 'Montenegro'),  -- Jedinstvo BP
    ('0b13aa6b-03d2-5386-86b1-f876fb69f58c'::uuid, 'Montenegro'),  -- Kom Podgorica
    ('dc5106ce-f881-5a87-804b-dcb4dedddde2'::uuid, 'Montenegro'),  -- OFK Mladost Donja Gorica
    ('cb09a5a9-bd12-535a-8e92-14244692b2c6'::uuid, 'Montenegro'),  -- OFK Titograd
    ('d5848411-8886-56be-9104-ddf5686be334'::uuid, 'Montenegro'),  -- Rudar Pljevlja
    ('dc502c98-1a88-5dad-b939-d2d8d6693fd2'::uuid, 'Montenegro'),  -- Zeta
    ('743abb00-1d51-5d74-8aa5-01bc013806ce'::uuid, 'Morocco'),  -- Chabab Mohammedia
    ('d0b6204c-382a-56e1-a8ef-76759605a42a'::uuid, 'Morocco'),  -- MCO Oujda
    ('390023f5-6b81-5534-a114-93894efb5c25'::uuid, 'Morocco'),  -- OCK Khouribga
    ('e264a1e9-a69b-5810-bfed-96ed34d10bbe'::uuid, 'Morocco'),  -- Olympic Club de Safi
    ('1f27918f-41b2-5c68-809f-8ae2589c4f78'::uuid, 'Morocco'),  -- Olympique Dcheïra
    ('cd9cafe1-23ed-5261-acd5-ddb21f97d0f2'::uuid, 'Morocco'),  -- Rapide Club Oued Zem
    ('ed30626b-f596-5516-bcf4-41b1d9491a46'::uuid, 'Morocco'),  -- Salmi
    ('acb05228-72cb-5192-940b-2fdd0cc1bbf5'::uuid, 'Morocco'),  -- Union Yacoub El-Mansour
    ('3bdd95db-4d6e-5dd8-900d-fa91f1091b9a'::uuid, 'Morocco'),  -- Youssoufia Berrechid
    ('bd96d900-d93c-5579-be59-2d3d7cac4853'::uuid, 'Netherlands'),  -- ACV
    ('1ebe406d-807d-5b41-9886-e1a2088517d1'::uuid, 'Netherlands'),  -- ADO '20
    ('174c6b64-bb96-5907-9098-4eada6a0d969'::uuid, 'Netherlands'),  -- AFC
    ('4db108f3-348d-52c9-b3a3-7592634b1e79'::uuid, 'Netherlands'),  -- ASWH
    ('d3e349c8-a131-5d10-9b67-73cd81e32b56'::uuid, 'Netherlands'),  -- Ajax Amateurs
    ('c1a3828a-b205-535e-a053-5afc4a850673'::uuid, 'Netherlands'),  -- Ajax II
    ('6edb8970-ab08-5838-95b7-3935601634b4'::uuid, 'Netherlands'),  -- Ajax U19
    ('5a1362a5-e407-53b7-8a08-29865e48cf69'::uuid, 'Netherlands'),  -- Be Quick '28
    ('6360c361-6431-5bb7-a30e-511851dd3ebc'::uuid, 'Netherlands'),  -- Berkel
    ('1c77469b-7cc6-55fd-8d27-cb0cad4da66e'::uuid, 'Netherlands'),  -- DTS Ede
    ('853f7c15-8134-5fd8-aa09-a7c3229aea3c'::uuid, 'Netherlands'),  -- Excelsior
    ('94953074-7fd0-573e-911f-7d94ce8bcbf5'::uuid, 'Netherlands'),  -- Excelsior
    ('1bc9c163-5e9c-5e1d-9f2f-2a90506145a2'::uuid, 'Netherlands'),  -- Excelsior Maassluis
    ('4acdf9d6-5a14-5155-86a2-304b4d019558'::uuid, 'Netherlands'),  -- G.A. Eagles
    ('43b50f23-018e-5391-818e-1b8ae6da9ae0'::uuid, 'Netherlands'),  -- Go Ahead Eagles
    ('9c00ecc8-3960-54fb-850c-2ca340ccdab0'::uuid, 'Netherlands'),  -- Graafschap U19
    ('50756087-06db-5d8b-bd9d-de41fc562c1a'::uuid, 'Netherlands'),  -- Groningen
    ('7c2da70f-eda3-5a21-b2aa-7227f63e1031'::uuid, 'Netherlands'),  -- HERA United
    ('200af1e0-0291-5dfa-989c-da26572d7265'::uuid, 'Netherlands'),  -- Heerenveen
    ('04188b45-d1f1-5543-8642-f13db18379bb'::uuid, 'Netherlands'),  -- Hera United W
    ('ec65c2f8-7c0c-5fd1-a291-7ffbbb7c5209'::uuid, 'Netherlands'),  -- Jong Ajax W
    ('6675e4f7-a2d4-59d1-ae4e-38bc20742dd6'::uuid, 'Netherlands'),  -- Jong FC Volendam
    ('1de4b0e5-2bbc-5781-b8de-290cbef20468'::uuid, 'Netherlands'),  -- Jong PSV
    ('d9dcadc9-3d6f-590a-bf3f-fd5b22d21a28'::uuid, 'Netherlands'),  -- Lisse
    ('ee1e69ef-7810-53ce-b3b1-57ac770bf438'::uuid, 'Netherlands'),  -- NAC Breda
    ('516cb9c3-a837-5eab-b921-78e1f56f2e04'::uuid, 'Netherlands'),  -- NAC Breda W
    ('cba24e74-5544-53a9-bd93-16e3198c05b8'::uuid, 'Netherlands'),  -- Nijmegen U19
    ('bdd7e4a8-19da-5e02-a76f-42bcce60b54b'::uuid, 'Netherlands'),  -- Noordwijk
    ('04345b11-4714-5e7f-81ff-ed26cf6a61d0'::uuid, 'Netherlands'),  -- OFC Oostzaan
    ('9c16f916-4edd-51fc-a66c-13935f99e757'::uuid, 'Netherlands'),  -- PSV II
    ('a9475f21-a11c-552b-b4d5-34d5e0691556'::uuid, 'Netherlands'),  -- RKC Waalwijk
    ('d988ad47-06d6-5e58-82e3-c19f57e4d75c'::uuid, 'Netherlands'),  -- RV & AV Sparta
    ('b39f1b2f-083f-5175-8a27-b024604e391a'::uuid, 'Netherlands'),  -- Rijnvogels
    ('8019d3ed-11be-518e-a940-a4b7d7376aef'::uuid, 'Netherlands'),  -- Rijnvogels W
    ('035c8962-f560-518d-941f-ed25b28e5b18'::uuid, 'Netherlands'),  -- SV Saestum
    ('e1590abe-7b14-5c21-b732-d98cd2f25857'::uuid, 'Netherlands'),  -- SV Saestum II
    ('3e1cbc72-1795-50dc-980a-1cdca2e8a264'::uuid, 'Netherlands'),  -- SVV Scheveningen
    ('451bcf0b-978d-54a1-93f0-ebb16d0bb439'::uuid, 'Netherlands'),  -- Sittard
    ('5254118b-0673-5720-9a96-8a9f331bb0bb'::uuid, 'Netherlands'),  -- Sparta Rotterdam
    ('a149fe81-e09a-5b2c-9d84-b8a11501db7d'::uuid, 'Netherlands'),  -- Sparta Rotterdam U19
    ('60cc0bcd-aece-51c0-a10a-85e06c5f3bdb'::uuid, 'Netherlands'),  -- TEC
    ('1a969aee-18f1-5a40-9e36-65c5f7232a7e'::uuid, 'Netherlands'),  -- Telstar
    ('781a88a1-c3dd-51ae-9a27-02e1f4aa27b8'::uuid, 'Netherlands'),  -- Ter Leede W
    ('547d8d20-c8b3-528d-9dba-2546d1166338'::uuid, 'Netherlands'),  -- Trekvogels
    ('913fee5e-3006-564f-bcc8-50b117e4ef0f'::uuid, 'Netherlands'),  -- VDZ Arnhem
    ('34fdc6c0-554d-52a4-aaf2-5a6de1fa138a'::uuid, 'Netherlands'),  -- Wartburgia W
    ('ac0de794-e273-51ef-adca-c25627ee12f3'::uuid, 'Netherlands'),  -- Zwolle
    ('f9ded7a8-cb77-5b2a-8f41-b5075115df12'::uuid, 'Netherlands'),  -- Zwolle U19
    ('c3fe9d5a-3924-52d9-aaf7-17db3ae94ac9'::uuid, 'New Zealand'),  -- Auckland FC B
    ('717b9daf-da58-53c8-9432-838546aef670'::uuid, 'Niger'),  -- AS UAM
    ('cd7cb1d4-cc1b-5df7-a6f1-1e8e32119a44'::uuid, 'Niger'),  -- AS ZAM
    ('5a3019d4-92bc-50d7-ba10-9ea85904d0ee'::uuid, 'Niger'),  -- ASFAN
    ('19ed0a63-0baa-5c4c-8c8f-fcf8955df22a'::uuid, 'Niger'),  -- ASGNN
    ('d00e40db-f50b-59b4-9322-de3bce1031a5'::uuid, 'Niger'),  -- Douanes Niamey
    ('f912c574-660a-5d03-8439-6192fafd7bbf'::uuid, 'Niger'),  -- Espoir
    ('f79b8df1-36fa-555c-b569-37d69bbe0a80'::uuid, 'Niger'),  -- Liberte
    ('6d989a80-05e4-5f66-b81f-2cdba8429544'::uuid, 'Niger'),  -- Nigelec
    ('9c9dc0d7-3af3-5f32-9749-b1148ca4c766'::uuid, 'Niger'),  -- Niima
    ('48607b70-8747-5c2b-af66-1e6d7778e009'::uuid, 'Niger'),  -- Police
    ('030a9611-b666-51c2-b9d0-3801063fde24'::uuid, 'Niger'),  -- Sahel
    ('9085b1f7-9a72-5ccd-847f-a39876e7070b'::uuid, 'Niger'),  -- Tagour Provincial Club
    ('66eb7e2a-3ec6-586b-986a-1f506be9587e'::uuid, 'Niger'),  -- Tahoua
    ('41376dca-49b1-5802-9116-9cf5c391a33e'::uuid, 'Niger'),  -- US Gendarmerie
    ('9721a76b-4390-5cf6-a060-3d33074e1911'::uuid, 'Niger'),  -- Urana
    ('76927f69-4481-5499-a3c8-ba63c12e9d1a'::uuid, 'Niger'),  -- Wombeye
    ('4061900d-b52f-55ac-a59a-42786d2e69ba'::uuid, 'Nigeria'),  -- ABS
    ('85b8fa00-7570-54ad-b660-4df4ff248860'::uuid, 'Nigeria'),  -- Abakaliki
    ('2e2d6fd6-067d-5c79-ae92-3287b28faf5d'::uuid, 'Nigeria'),  -- Abia Comets
    ('4e117775-dbec-5dd6-b11d-a19b088585a1'::uuid, 'Nigeria'),  -- Adamawa Utd
    ('c7dbe2d1-e255-53fc-b69a-30533c325c63'::uuid, 'Nigeria'),  -- Akubudike
    ('93e4b670-199a-5a82-a33d-1540d26ade10'::uuid, 'Nigeria'),  -- Akwa United
    ('da2599b9-a36a-565d-9b68-f093bc7a17d3'::uuid, 'Nigeria'),  -- Basira
    ('a79daca3-1682-55a8-a438-cb4cce5de04c'::uuid, 'Nigeria'),  -- Bayelsa United
    ('9a887a08-5970-5539-95e9-3019c46459b2'::uuid, 'Nigeria'),  -- Beyond Limits FC
    ('6b385aef-d8cf-50b6-91ce-67cbe99a7376'::uuid, 'Nigeria'),  -- Bichi First
    ('7ef18657-292f-51ca-bdd6-bfdf843adfb3'::uuid, 'Nigeria'),  -- Crown FC
    ('12d81b03-e37c-56f7-87e2-fd5a1b2bbc09'::uuid, 'Nigeria'),  -- Daurama
    ('f3ee02e6-10f2-5f2b-b4fa-4e99bf6c010a'::uuid, 'Nigeria'),  -- Edel
    ('2a960ede-3ef3-5411-884d-da7599e29c52'::uuid, 'Nigeria'),  -- Ekiti United
    ('56e3d341-2650-5a01-9b7e-e4d1332ed2ca'::uuid, 'Nigeria'),  -- Eko United
    ('452ab7bb-f05c-52fc-9818-2515bae300b0'::uuid, 'Nigeria'),  -- El Kanemi
    ('dba5fed7-8c78-5c4b-9f12-fedb9b4205f5'::uuid, 'Nigeria'),  -- Godswill Akpabio
    ('35e4fa97-0921-5bb5-bdcc-72f1faf1ecb7'::uuid, 'Nigeria'),  -- Gombe
    ('95c907cf-4fe5-534a-89b2-4f9b20436e0d'::uuid, 'Nigeria'),  -- Heartland
    ('2d823094-549b-5579-b2be-d2bb02c36697'::uuid, 'Nigeria'),  -- Jigawa Golden Stars
    ('8cc4775d-8a4c-5d56-a515-7ebd0e53ca9e'::uuid, 'Nigeria'),  -- Kada Warriors
    ('ecdca574-28f4-5ebe-ad83-fc5b011f81de'::uuid, 'Nigeria'),  -- Kebbi
    ('ba51a475-7c6a-5800-94a2-404c65d8864d'::uuid, 'Nigeria'),  -- Khairu
    ('ec4c514a-3d48-5ed1-8725-a3cf37436b34'::uuid, 'Nigeria'),  -- Lobi Stars
    ('297f63fb-14cd-5219-8069-e80e3b5678e8'::uuid, 'Nigeria'),  -- Mighty Jets
    ('c3d3ef60-a9a2-50ac-a931-bec904642820'::uuid, 'Nigeria'),  -- Neurospark
    ('e342f6b4-7810-5a79-a8dc-c703a0f1ff6b'::uuid, 'Nigeria'),  -- Remo Stars
    ('e06a3ea3-ad14-57d0-96b1-e2594d9481ce'::uuid, 'Nigeria'),  -- Rivers United
    ('146f87e7-d484-5421-b0ba-f8b71b6afb19'::uuid, 'Nigeria'),  -- Rovers FC
    ('8b0fdf04-f8c7-5157-8953-f8493936ca18'::uuid, 'Nigeria'),  -- Smart City
    ('79842870-092c-5c92-916a-358a4dab9ede'::uuid, 'Nigeria'),  -- Sokoto
    ('3a78445e-f440-5397-b9d8-f1ca9a2dd42e'::uuid, 'Nigeria'),  -- Sporting Lagos
    ('e12fa448-fb66-5f9c-9795-408a014794bf'::uuid, 'Nigeria'),  -- Stormers
    ('9be40af6-68d3-52de-bd69-59f7b0757521'::uuid, 'Nigeria'),  -- Sunshine Stars
    ('972e259a-b3dc-5e1e-a0a5-9582254bc617'::uuid, 'Nigeria'),  -- Wikki Tourist
    ('47ecbee4-5fb4-5fbb-998d-55a4b062d80c'::uuid, 'Nigeria'),  -- Yobe Stars
    ('61d45980-9753-5d36-9a9b-feb8d69e1ecc'::uuid, 'Northern Ireland'),  -- Annagh United
    ('94b2115d-2f51-5896-ac83-880e6dfc404a'::uuid, 'Northern Ireland'),  -- Aquinas
    ('ee2af51e-28e1-5591-9532-35acaaf9fc12'::uuid, 'Northern Ireland'),  -- Ards
    ('f5d11333-95f4-5834-a2ae-734bb6b168ce'::uuid, 'Northern Ireland'),  -- Ards Rangers
    ('8504f579-47fb-57f9-a2f2-cce896877b54'::uuid, 'Northern Ireland'),  -- Armagh
    ('47314a91-95cb-5097-be19-582cdf13772a'::uuid, 'Northern Ireland'),  -- Ballinamallard United
    ('8e04b24d-e852-5b86-a85d-dc5981771f86'::uuid, 'Northern Ireland'),  -- Ballymacash
    ('7f34357a-b48f-5484-be0c-e9d3b934a1bb'::uuid, 'Northern Ireland'),  -- Ballymoney
    ('5eb6a35c-d1f6-5daa-bb74-459d15b181ce'::uuid, 'Northern Ireland'),  -- Comber Rec
    ('2f78a4a1-a9ef-51ed-aea9-1c9e5a5de33e'::uuid, 'Northern Ireland'),  -- Dundela
    ('76589e3b-a1bc-56a8-a88d-20f189dc1aa1'::uuid, 'Northern Ireland'),  -- Glenavon
    ('fe8a8054-02d0-5aa3-bc49-7e2f66de71fa'::uuid, 'Northern Ireland'),  -- Harland & Wolff Welders F.C.
    ('976bbaa7-e75f-548f-8b36-5999949c1adb'::uuid, 'Northern Ireland'),  -- Institute
    ('5f3353a7-32e9-520c-ab80-51d605538a42'::uuid, 'Northern Ireland'),  -- Loughgall
    ('18047a62-0ab2-576f-819d-2a924931c8c4'::uuid, 'Northern Ireland'),  -- Moyola Park
    ('0db7762a-403d-5c13-9adc-688156792d8c'::uuid, 'Northern Ireland'),  -- Newington
    ('f7448b41-91c1-5602-ad94-4fa719697e31'::uuid, 'Northern Ireland'),  -- Newington FC
    ('e9218739-bcc2-5a0e-9e98-88dfedcd3c55'::uuid, 'Northern Ireland'),  -- Newry City AFC
    ('1a7f5a03-7bca-52fd-a45a-405bca4bb81b'::uuid, 'Northern Ireland'),  -- Oxford Sunnyside FC
    ('d08e517a-8daa-5f77-87d0-cb6a79e9db11'::uuid, 'Northern Ireland'),  -- Queen's University
    ('42334926-aea9-5eb4-9332-ceaf44e4e488'::uuid, 'Northern Ireland'),  -- Rathfriland Rangers
    ('f3b169be-520f-5280-9656-84d600dfde09'::uuid, 'Northern Ireland'),  -- Shankill
    ('e5282784-06d7-50ea-8d4c-f2462b24ae1e'::uuid, 'Northern Ireland'),  -- St. James' Swifts
    ('6eafe14f-34ac-5a6c-89ca-ae5f16d6bc92'::uuid, 'Northern Ireland'),  -- Strabane Athletic
    ('d626427b-dfb1-5afa-8b97-40c2401e93ce'::uuid, 'Northern Ireland'),  -- Warrenpoint Town
    ('86754b3c-2f53-5b67-a1ef-b4bd6982b0c9'::uuid, 'Norway'),  -- Aalesund
    ('1124735e-e789-5023-b116-6fa49b125342'::uuid, 'Norway'),  -- Aalesund 2
    ('e59721a7-ca5c-50c6-aa5c-aff5e4965e92'::uuid, 'Norway'),  -- Aurskog Finstadbru
    ('d6017f6f-9bc0-5905-b5cb-3c0ee73b0450'::uuid, 'Norway'),  -- Brann 2
    ('4ad3daf3-c204-56e4-9229-008df4b6bbda'::uuid, 'Norway'),  -- Brodd
    ('f1c137b5-b17c-5077-8582-356b508855d6'::uuid, 'Norway'),  -- Bryne (W)
    ('27f3da03-2986-515c-8752-7bfbf6cf54a4'::uuid, 'Norway'),  -- Eidsvold TF
    ('78ef5179-394a-5c9a-99a9-530f860f1e23'::uuid, 'Norway'),  -- Elverum
    ('2bfe907a-2c5b-570b-ad17-4147ec823a82'::uuid, 'Norway'),  -- Finnsnes
    ('6880162b-a7e8-5c52-a116-def7866fed31'::uuid, 'Norway'),  -- Flekkerøy
    ('3ef4f12d-caee-58d0-a378-0057431fb74a'::uuid, 'Norway'),  -- Follo
    ('ab921f3b-6215-516f-9aa6-a02a9f0c6227'::uuid, 'Norway'),  -- Fredrikstad
    ('0f38ed1c-2f90-5d15-82a6-c8e34b90ce78'::uuid, 'Norway'),  -- Frigg (W)
    ('986f13e7-2b4e-5c0b-b508-80978f01c97d'::uuid, 'Norway'),  -- Fyllingsdalen (W)
    ('fd445f0c-c640-5588-8b13-df2901a11c22'::uuid, 'Norway'),  -- Gneist
    ('2db43f45-9ef2-5632-98eb-4de313161da7'::uuid, 'Norway'),  -- Grei
    ('58612141-1293-5ff5-83fc-db8b4a47dc83'::uuid, 'Norway'),  -- Grei Kvinner Elite (W)
    ('19240d7a-47c2-5923-8ca3-bf839b8747f3'::uuid, 'Norway'),  -- HamKam (W)
    ('1e59ac7d-1ecd-5c0f-8c41-df7c88ddd9cb'::uuid, 'Norway'),  -- Hamarkameratene
    ('14732a2f-45ea-5c05-99aa-2fdd9b2c3d4a'::uuid, 'Norway'),  -- Harstad
    ('3ef6a6a7-5aa4-5659-bce7-151b32b0b7a4'::uuid, 'Norway'),  -- Haugesund 2
    ('c77e2695-9c65-5360-8bc9-7ddaefcbb01c'::uuid, 'Norway'),  -- Herd
    ('6d3bc785-4c38-572c-970f-47d929d57ba1'::uuid, 'Norway'),  -- Hinna FK
    ('49f27e8f-6002-54ab-a566-167adbb044c0'::uuid, 'Norway'),  -- Hødd (W)
    ('bb636ae5-fd6d-5413-a9f2-e87f019a8711'::uuid, 'Norway'),  -- Hønefoss
    ('b014c684-595d-5f84-ba87-70c133d0667b'::uuid, 'Norway'),  -- IK Start (W)
    ('6e4cee2f-919e-5e38-bf8b-1f39293df9c9'::uuid, 'Norway'),  -- Junkeren
    ('0cc72ae0-3545-548a-8b56-4c49b7e43466'::uuid, 'Norway'),  -- KFUM
    ('ff75d666-164c-567d-b8d4-2b9620505056'::uuid, 'Norway'),  -- KFUM 2
    ('40743dd4-d205-5820-879d-f1a62838b702'::uuid, 'Norway'),  -- KIL/Hemne (W)
    ('aceb171f-e6be-558b-9e60-e8371801d6da'::uuid, 'Norway'),  -- Kjelsås
    ('64f4804f-9fed-565d-9786-bb034fd8d024'::uuid, 'Norway'),  -- Klepp (W)
    ('ecdadbf5-482b-5d6e-b584-bb3a0e594cb6'::uuid, 'Norway'),  -- Kolbotn (W)
    ('7eecc3b7-97c8-590c-93a2-f781f151bad7'::uuid, 'Norway'),  -- Kongsvinger
    ('7dcf8fa7-48c5-5dc2-b663-0a498497c944'::uuid, 'Norway'),  -- Kongsvinger 2
    ('ce2893a5-c39c-54e5-b3fb-19bdb3a57ea2'::uuid, 'Norway'),  -- Lillestrøm
    ('574c516b-cb11-512c-9d9b-e76cf7dda500'::uuid, 'Norway'),  -- Lillestrøm 2
    ('41598216-1f7a-5a27-bfea-113fa4d08829'::uuid, 'Norway'),  -- Lyn 2
    ('2b9ecaa0-865e-5866-974f-69ff5bee0452'::uuid, 'Norway'),  -- Lørenskog
    ('82bd0229-24e4-547c-8d73-4ccedeb9fddd'::uuid, 'Norway'),  -- Madla
    ('9eee772d-8d58-5bbd-94db-3beff44dc5e3'::uuid, 'Norway'),  -- Malvik (W)
    ('f96160b8-f9f5-5066-9f5e-4773d70ec50d'::uuid, 'Norway'),  -- Medkila (W)
    ('4c03430c-25e3-556d-b8ca-263ecaf1df38'::uuid, 'Norway'),  -- Melhus
    ('d257d650-c149-50f9-bd7b-1e584a754637'::uuid, 'Norway'),  -- Molde
    ('b7cfd2bb-d6f1-52a5-aa6d-716398367c68'::uuid, 'Norway'),  -- Molde 2
    ('50e494eb-45db-5383-9921-34f0cec030bf'::uuid, 'Norway'),  -- Odds Ballklubb (W)
    ('94c77003-eb0e-5d51-92eb-4d82309d6810'::uuid, 'Norway'),  -- Odds Ballklubb 2
    ('b572cb5c-4127-551d-9997-115080e4e6f6'::uuid, 'Norway'),  -- Rana FK
    ('f4c1d5d5-8536-5904-a7fc-a59732d789fa'::uuid, 'Norway'),  -- Rana FK (W)
    ('99a98114-1e97-5441-a2e8-9af31148723f'::uuid, 'Norway'),  -- Ranheim 2
    ('ccd38c14-def8-5cd8-9779-b3109a2fd57c'::uuid, 'Norway'),  -- Rosenborg
    ('944482bc-d359-5dc4-a265-b01cf6839946'::uuid, 'Norway'),  -- Rosenborg 2
    ('19a9935c-18f3-5c28-abae-b1f2bc9d5cd1'::uuid, 'Norway'),  -- Råde
    ('593c775d-07a1-5d22-b6b6-8ecf23f5d7ee'::uuid, 'Norway'),  -- Rælingen
    ('abdef93d-e517-575d-9efe-fa077d2838b0'::uuid, 'Norway'),  -- Sandefjord 2
    ('ddd875be-bfd3-558c-aa93-914db41d9361'::uuid, 'Norway'),  -- Sarpsborg 08
    ('dccfd20b-e6fe-51db-af00-976e14bce89a'::uuid, 'Norway'),  -- Sarpsborg 08 2
    ('29686302-74d8-5f9a-a13e-2582adac3a4e'::uuid, 'Norway'),  -- Skedsmo
    ('68030745-12da-59e1-b4f1-e27ef6df9719'::uuid, 'Norway'),  -- Skeid
    ('bd5d619d-2a76-5294-b9a6-3f1829c1daa1'::uuid, 'Norway'),  -- Skjervøy
    ('6d06894b-e5fd-5703-b655-58132f5d10d0'::uuid, 'Norway'),  -- Skjetten
    ('5be5d6b1-8e22-5af7-9e06-5da75f34da73'::uuid, 'Norway'),  -- Sogndal (W)
    ('57061b68-5d7a-5596-a170-0e5d8ffef6fa'::uuid, 'Norway'),  -- Sogndal 2
    ('392a560e-6b49-5979-9fbe-0fce863dfa0f'::uuid, 'Norway'),  -- Stabæk 2
    ('219a4bf1-179e-5343-886c-907598599683'::uuid, 'Norway'),  -- Start
    ('76ac4662-c060-5fec-ac4f-420f23a77ee2'::uuid, 'Norway'),  -- Stjørdals Blink
    ('f96c429f-b9c3-5f5f-813c-1b64de710525'::uuid, 'Norway'),  -- Strindheim
    ('9b3df70b-5331-586e-a35b-bcd008e6b2ce'::uuid, 'Norway'),  -- Strømsgodset (W)
    ('14d18672-819a-5e50-af66-56e654876969'::uuid, 'Norway'),  -- Strømsgodset 2
    ('f8c7affe-1191-52bb-aa41-4828c3cf8072'::uuid, 'Norway'),  -- Tromsø
    ('d39af0ee-cc55-5ff3-992e-5ca7f615f563'::uuid, 'Norway'),  -- Tromsø (W)
    ('88345973-3d72-5fc6-b8fd-be4a8d81b8d8'::uuid, 'Norway'),  -- Tromsø 2
    ('6a520b3d-005a-5bad-95a1-9a6fbfb615d7'::uuid, 'Norway'),  -- Trygg/Lade
    ('8d627783-1e23-5e31-b411-167c6413a3ee'::uuid, 'Norway'),  -- Ulfstind
    ('363ed472-8789-59cd-ba65-48ae4e9f50dc'::uuid, 'Norway'),  -- Ull/Kisa
    ('32a68b92-db6f-593f-9351-aed657a5724c'::uuid, 'Norway'),  -- Ullern
    ('01030458-8833-525b-ac3a-3e0fc03409d0'::uuid, 'Norway'),  -- Varhaug
    ('5b17d3cc-4ad0-5ca5-a45d-c44ba42e889d'::uuid, 'Norway'),  -- Viking 2
    ('33c7e31d-b8ad-557d-8a4b-5b1a9d3077b9'::uuid, 'Norway'),  -- Vålerenga
    ('b707c327-c100-5712-91d4-76b2a1395f96'::uuid, 'Norway'),  -- Vålerenga 2
    ('38628979-90d0-5169-96a5-5c06629ffa15'::uuid, 'Norway'),  -- Åkra
    ('537260fd-9f27-5627-8637-d3fa695832a4'::uuid, 'Norway'),  -- Åsane (W)
    ('d7ac90cd-4eb5-5e35-8f3e-4f2872f4a7af'::uuid, 'Norway'),  -- Åsane 2
    ('63b298e6-4c37-5e54-8c6c-2445efad9228'::uuid, 'Norway'),  -- Øygarden FK
    ('2be7ca2c-b8a1-555a-9b67-1121f2257ca6'::uuid, 'Oman'),  -- Majees SC
    ('8083c383-a06f-5a13-ad29-2f63f25b157a'::uuid, 'Paraguay'),  -- 1 de Enero
    ('77ffc993-e758-5c65-9edf-bce6155f31a1'::uuid, 'Paraguay'),  -- 1 de Marzo
    ('f6e0c75d-afe4-5dea-969e-96ffe3aa34a0'::uuid, 'Paraguay'),  -- 1 de Marzo Pilar
    ('37d92959-1e89-5c27-9906-153fa2763c1e'::uuid, 'Paraguay'),  -- 12 de Junio
    ('e997d0e6-4121-5296-9091-ded40692e6d9'::uuid, 'Paraguay'),  -- 12 de Octubre SD
    ('f8110e29-6580-5a9b-8455-e09be34ee505'::uuid, 'Paraguay'),  -- 22 de Setiembre
    ('b567e539-df28-5c64-a65d-905e5d954627'::uuid, 'Paraguay'),  -- 24 de Setiembre
    ('44f63680-3885-540f-9b9f-1bcb49493908'::uuid, 'Paraguay'),  -- 29 de Setiembre
    ('d0f8d696-9f75-5e31-aa57-a27ac1455841'::uuid, 'Paraguay'),  -- 4 de Mayo
    ('455f7487-eb9e-56ef-b335-3ae710f716c2'::uuid, 'Paraguay'),  -- 5 de Octubre
    ('5295c554-7af4-5112-bf2c-4143dec1e415'::uuid, 'Paraguay'),  -- Atlético Juventud
    ('62c3fdb2-f547-591c-86a1-fb31022d6ca2'::uuid, 'Paraguay'),  -- Atyra FC
    ('637c3774-8fd6-595b-bf78-4f1113ce543e'::uuid, 'Paraguay'),  -- Benjamin Aceval
    ('b24dccdf-105b-55fe-81f5-5a1b5ed0ccff'::uuid, 'Paraguay'),  -- CS Limpeno
    ('0640122f-096e-58df-9e73-513b9350b69c'::uuid, 'Paraguay'),  -- CS Union
    ('08e79e2f-ca6c-5497-82fd-1dfe91dac6c0'::uuid, 'Paraguay'),  -- Club Cristobal Colon
    ('d2023348-3f22-560a-99b3-a83118d65db5'::uuid, 'Paraguay'),  -- Deportivo Capiata
    ('5ea12ed1-5832-54fb-9e5d-5b509f17b869'::uuid, 'Paraguay'),  -- Deportivo Juventud
    ('88225c49-8717-5170-afa8-1a06387d7e55'::uuid, 'Paraguay'),  -- Encarnacion FC
    ('0002c90c-5b04-5c9f-b33f-81ed08514d71'::uuid, 'Paraguay'),  -- Guaraní Paraguari
    ('57d4b790-b450-5c85-a261-801c020474fe'::uuid, 'Paraguay'),  -- Guaraní de Fram
    ('6b8dde8c-69cd-5897-946c-5df373d7c90d'::uuid, 'Paraguay'),  -- Guaraní de Trinidad
    ('2e1073d9-4ab5-55fa-8349-db063c0c1036'::uuid, 'Paraguay'),  -- Humaita
    ('9e533150-d1b3-50b0-98fa-67c0d6dbefc9'::uuid, 'Paraguay'),  -- Karai Chive
    ('209b17e2-a3cc-54df-a0b7-5689651b50e7'::uuid, 'Paraguay'),  -- Mariscal Estigarribia
    ('547cebdf-f4d9-5d88-988c-7d10829ac596'::uuid, 'Paraguay'),  -- Minga Guazu
    ('0932e17a-61ce-560b-904a-f31f0b3fc887'::uuid, 'Paraguay'),  -- Paraguari AC
    ('13f17071-7d79-5d0c-b834-95e2445af37d'::uuid, 'Paraguay'),  -- Pastoreo FC
    ('96c97f75-1633-5e92-a90f-aea497df0abb'::uuid, 'Paraguay'),  -- Presidente Hayes
    ('55c526da-d452-5e8d-bfec-3b134d0ce5cb'::uuid, 'Paraguay'),  -- Salto del Guaira
    ('8a403edb-8ef3-584c-aaec-d71e31f34fc1'::uuid, 'Paraguay'),  -- Sastreno
    ('c6ef56fb-9d48-56d5-9efa-b28cb6bdab09'::uuid, 'Paraguay'),  -- Silvio Pettirossi
    ('c8d44ed6-189f-5c40-9460-20528442b920'::uuid, 'Paraguay'),  -- Sport Primavera
    ('df37084c-f68c-50ce-a632-f54cd24f9947'::uuid, 'Peru'),  -- ADA Jaen
    ('677b5ba2-e3be-53e8-ad7c-76d2b328b7eb'::uuid, 'Peru'),  -- Carlos Mannucci
    ('d20a9f24-5d40-53cc-8478-948901f0e0a9'::uuid, 'Peru'),  -- Los Chankas
    ('1fe45897-36d2-5859-ae7f-4741c4cea163'::uuid, 'Peru'),  -- U. San Martin
    ('01b8bdcb-19ef-54f1-9cac-ef95fba8aabc'::uuid, 'Peru'),  -- Union Comercio
    ('425843c8-9354-5e2a-843b-266be77eea5d'::uuid, 'Poland'),  -- Arka Gdynia
    ('68078e89-7f57-5a05-8f92-ced67924c28a'::uuid, 'Poland'),  -- Bielsko-Biala
    ('6be88a61-dbda-55f8-a9cc-5e2a0437b021'::uuid, 'Poland'),  -- Bytovia Bytow
    ('9dd7d44a-ca8b-5329-be91-1f878effc209'::uuid, 'Poland'),  -- Błękitni Stargard
    ('a1be46ac-6f73-53e1-a89b-7cd6c1a16283'::uuid, 'Poland'),  -- Chojniczanka
    ('43bd8e27-f535-503f-b634-853dfa1b8d96'::uuid, 'Poland'),  -- Chrobry Glogow
    ('b4c98a0a-d733-5dff-8ce5-11547f17ec5f'::uuid, 'Poland'),  -- GKS Bełchatów
    ('df440b95-b410-5027-8448-5447fc2c08bc'::uuid, 'Poland'),  -- Garbarnia
    ('85e9b67e-b05b-5e17-97da-e17287bf3593'::uuid, 'Poland'),  -- Grodzisk M.
    ('f2e473d5-3d5b-591c-b6be-94322926f19f'::uuid, 'Poland'),  -- LKS Lodz
    ('88820ad5-1065-5470-9e59-8643a7dbcddf'::uuid, 'Poland'),  -- Lech Poznań ll
    ('2db1dd2e-3ad3-5c18-9659-4ad84bc76f12'::uuid, 'Poland'),  -- Lechia Gdansk
    ('add10513-10ef-52f1-9d79-5cb0e6743ad7'::uuid, 'Poland'),  -- Leczna
    ('54f2bae6-bdf3-5a09-925b-7a8305861803'::uuid, 'Poland'),  -- Legia II
    ('02b7b1a2-782b-55a3-aa5c-06f0bdd43525'::uuid, 'Poland'),  -- Legia Warszawa
    ('ca371aba-2411-5873-8dc3-04b1b5c9ead4'::uuid, 'Poland'),  -- Legnica
    ('46a03c59-6f8f-5273-9e13-f78ae7967fc1'::uuid, 'Poland'),  -- Odra Opole
    ('3398d055-d16a-5d63-9d5e-fa0af02bcabf'::uuid, 'Poland'),  -- Ol. Grudziadz
    ('b43d807c-48ea-5a0d-a590-a5ee5366421f'::uuid, 'Poland'),  -- Podbeskidzie
    ('9b20f304-7b3e-5b6f-98ad-ed9723f084e9'::uuid, 'Poland'),  -- Pogon Siedlce
    ('6974a24c-5776-5839-844e-e1c533538bf0'::uuid, 'Poland'),  -- Polkowice
    ('c1f252ee-5ade-5424-afaa-6f40a437edc4'::uuid, 'Poland'),  -- Polonia Bytom
    ('744b8e4a-4ba1-5082-ab5b-54d865693d98'::uuid, 'Poland'),  -- Polonia Warszawa
    ('aa35e643-6bcf-54c2-b3c7-52b22c5e3ae6'::uuid, 'Poland'),  -- Puszcza
    ('a1c907bf-a7ea-5de2-a8a0-efbe68d1b661'::uuid, 'Poland'),  -- Radunia Stężyca
    ('3261f65f-ecb6-501e-b485-8b1dfdba6f3f'::uuid, 'Poland'),  -- Rakow
    ('dc0e3724-b835-5df0-8e50-20cddf76fa1f'::uuid, 'Poland'),  -- Ruch Chorzow
    ('0122d9c5-76ac-538c-9c15-0295b3200da6'::uuid, 'Poland'),  -- S. Rzeszow
    ('02775eab-a423-5688-9f65-fd3f560e4aa7'::uuid, 'Poland'),  -- S. Wola
    ('0a8054d7-7175-5e95-8b5e-764a7b241ede'::uuid, 'Poland'),  -- Siarka Tarnobrzeg
    ('6d00f705-2510-5c48-831e-f10c0f018b14'::uuid, 'Poland'),  -- Skierniewice
    ('770afcfe-4a07-57f8-880c-b8872ff766ba'::uuid, 'Poland'),  -- Skierniewice
    ('81b026db-70eb-59f7-911a-1235844a014b'::uuid, 'Poland'),  -- Sokół Ostroda
    ('c7d5106c-ddca-5ee8-8eb7-c0151b4c81b4'::uuid, 'Poland'),  -- Stal Mielec
    ('0dd0adcc-2ee6-59a0-95cb-5e3b599e0620'::uuid, 'Poland'),  -- Stomil Olsztyn
    ('fa89c18e-e38e-5863-a8f3-d602285c9eee'::uuid, 'Poland'),  -- Termalica B-B.
    ('f88553cb-9333-5165-b1dd-b0068deb2c7b'::uuid, 'Poland'),  -- Tychy
    ('bd587fce-5d2d-53d7-bd83-294e5e716fd6'::uuid, 'Poland'),  -- Warta Poznan
    ('1f3e65c3-7da9-5039-b805-e6711c5bdb95'::uuid, 'Poland'),  -- Wieczysta Krakow
    ('5c66a85b-5d53-5bd6-b003-f54859cf9d27'::uuid, 'Poland'),  -- Wigry Suwałki
    ('35db2740-8038-52e2-91f6-6aecc96ab473'::uuid, 'Poland'),  -- Zielona Gora
    ('519e46b8-8733-5240-8d37-651ac7f72d89'::uuid, 'Poland'),  -- Śląsk Wrocław ll
    ('4c1c35de-eb57-5a50-82cc-eeb56bc10f16'::uuid, 'Portugal'),  -- ACDR Lamelas
    ('f6ba6488-45d0-5dc4-86e7-42cb00d34285'::uuid, 'Portugal'),  -- AVS Futebol SAD
    ('7e7e7fc4-dd7a-54dd-93b1-9114a2e1faae'::uuid, 'Portugal'),  -- Academico Viseu
    ('dcd8938a-e1b6-5ed9-8135-e22e43813149'::uuid, 'Portugal'),  -- Académica Coimbra SF
    ('0a34c66b-6013-597e-9d54-6732cd8875a3'::uuid, 'Portugal'),  -- Alcochetense
    ('0ed1d376-e39d-51b8-ac4c-44930a19dce2'::uuid, 'Portugal'),  -- Alianca de Gandra
    ('673654e7-e249-539c-a92e-af911f4e4985'::uuid, 'Portugal'),  -- Alverca
    ('c4a00bef-e025-52f4-b3a3-b623b94c1ba2'::uuid, 'Portugal'),  -- Alverca
    ('0f1e28ac-b09c-5928-916f-5b92ab83abf3'::uuid, 'Portugal'),  -- Alverca B
    ('fb083829-9e97-5e0c-879b-6f26db8cd9c8'::uuid, 'Portugal'),  -- Alverca W
    ('8df80e8d-2133-5c27-b599-a090e3d99f40'::uuid, 'Portugal'),  -- Arouca
    ('fc2de539-1415-567c-a10f-c97109daab51'::uuid, 'Portugal'),  -- Arouca
    ('5d800e4e-7544-5bb2-b167-833e447d1b87'::uuid, 'Portugal'),  -- Barreirense
    ('9c29871b-4b82-556c-98b4-28aa6ad5ae79'::uuid, 'Portugal'),  -- Benfica
    ('a6003cdb-15d5-5498-90a0-89214a299917'::uuid, 'Portugal'),  -- Benfica
    ('043875d6-efc4-5a42-a335-e1aa6b23d682'::uuid, 'Portugal'),  -- CDC Montalegre
    ('23dff7e9-ad46-5cc4-86d1-19e165d2abb5'::uuid, 'Portugal'),  -- CF Benfica W
    ('82a7fa85-1dde-5d1e-9684-c5cf124b5d1e'::uuid, 'Portugal'),  -- Casa Pia
    ('43298b06-276e-517d-80cf-04e64470215d'::uuid, 'Portugal'),  -- Chaves B
    ('09d252bc-f8f4-59a5-9102-bb937aa5c116'::uuid, 'Portugal'),  -- Cova da Piedade
    ('e96df467-6934-5fe0-88fb-ad8aeca1f521'::uuid, 'Portugal'),  -- Cova da Piedade SAD
    ('ddd0067d-ed73-512c-9bbe-b763b475975b'::uuid, 'Portugal'),  -- Escola Setubal W
    ('25beedd1-cf31-5784-9c1f-af470dd403b0'::uuid, 'Portugal'),  -- Estoril
    ('f258defb-3844-5766-bdcc-40c81854ae5d'::uuid, 'Portugal'),  -- Estrela
    ('30e7eb33-b8d4-5282-8f3c-7af96cb47652'::uuid, 'Portugal'),  -- Estrela da Amadora
    ('44320753-f0dc-5324-92ad-4192634fe9dc'::uuid, 'Portugal'),  -- Famalicao
    ('021c68e6-4709-52a9-995a-fcff0032a5af'::uuid, 'Portugal'),  -- Famalicão
    ('5e2dbf8c-41ee-59e1-b3a8-3abe88ddad07'::uuid, 'Portugal'),  -- Fazendense
    ('ddce2983-f5c0-5ed6-b7f3-070a0845b38f'::uuid, 'Portugal'),  -- Ferreira Zêzere
    ('9424970f-f496-5406-b60e-d38567a8945b'::uuid, 'Portugal'),  -- Florgrade
    ('15539ceb-e28f-581a-a595-388479e931be'::uuid, 'Portugal'),  -- Fátima
    ('26df6882-0740-5a6e-939c-7d84405c98d6'::uuid, 'Portugal'),  -- GD Peniche
    ('9475a9e4-2595-5a76-b08b-7297147267fc'::uuid, 'Portugal'),  -- Gil Vicente
    ('0075b4a4-481e-51de-98f3-7480539bd5fc'::uuid, 'Portugal'),  -- Malveira
    ('5de0d009-3af9-5517-9da6-001a903ff746'::uuid, 'Portugal'),  -- Maria de Fonte
    ('3779b5fd-5a06-516b-b09a-ca7a270376dd'::uuid, 'Portugal'),  -- Marinhense
    ('134a297d-5cbb-5102-a169-8e8c7ae21607'::uuid, 'Portugal'),  -- Maritimo
    ('d9de6eab-fc69-5fc6-a5c2-c643349dd0b5'::uuid, 'Portugal'),  -- Moreirense
    ('addaaee3-466a-5350-9f5b-29c84616b646'::uuid, 'Portugal'),  -- Mortágua FC
    ('142d5aee-4905-5972-98c2-f8307edeffcd'::uuid, 'Portugal'),  -- Nacional
    ('53f0a606-7d43-5025-aa94-5076c965c663'::uuid, 'Portugal'),  -- Nacional
    ('fccf7300-a7be-5577-a52a-f824024567df'::uuid, 'Portugal'),  -- Nogueirense
    ('8ff6ed72-4a82-57cf-9b48-2683ee01e09d'::uuid, 'Portugal'),  -- O Elvas CAD
    ('3b83604c-4ba1-5b65-aba2-b67aae76c863'::uuid, 'Portugal'),  -- Olhanense
    ('cf8cceb3-027d-596a-8b04-d450b57f7499'::uuid, 'Portugal'),  -- Operário
    ('9a8dea22-48c5-5fd6-994f-fe0939289e0b'::uuid, 'Portugal'),  -- Os Sandinenses
    ('874e82b7-027c-5fda-af2b-2219d96d5ed1'::uuid, 'Portugal'),  -- Ouriense W
    ('6ab0a0bf-70a3-53ee-88df-9fa449a24be7'::uuid, 'Portugal'),  -- Real SC W
    ('1ee515cc-e667-55bc-98b1-779bb8cd3848'::uuid, 'Portugal'),  -- Rio Ave
    ('6d6a43b3-3f28-5d01-80b1-367155fc6126'::uuid, 'Portugal'),  -- Rio Ave
    ('a5b3c153-5ecb-5bf5-9f3f-a96c2439c736'::uuid, 'Portugal'),  -- Salgueiros
    ('1b3adbe6-c4d9-575e-9d82-3bfe91cc7988'::uuid, 'Portugal'),  -- Santa Clara
    ('d3b8a296-4991-595b-9527-4218360b68a5'::uuid, 'Portugal'),  -- Santa Clara
    ('9361d242-0ec0-5932-98a0-97a726234a84'::uuid, 'Portugal'),  -- Tirsense
    ('6b93e87b-1eff-569d-83a5-2536be6d392c'::uuid, 'Portugal'),  -- Tirsense W
    ('baa9b60b-6a5f-5249-b8fd-5082c8acf171'::uuid, 'Portugal'),  -- União Serra
    ('c835194c-e3ad-5005-aa8b-a2d792b5b2a3'::uuid, 'Portugal'),  -- Vitoria Guimaraes
    ('9de1c431-dd9b-54d5-a26b-ba747a342da8'::uuid, 'Portugal'),  -- Vitória de Guimarães
    ('eaaaeaa4-5309-5a54-9023-892c3930954c'::uuid, 'Portugal'),  -- Vitória de Setúbal
    ('7f9115b9-9736-58f1-8b2b-d823ff74916b'::uuid, 'Qatar'),  -- Al Bidda
    ('9ff77b41-4e12-53ad-a0c0-50b473bd5b03'::uuid, 'Qatar'),  -- Al Gharafa 2
    ('4106e4e9-d8d2-5d90-8315-49dc548c82f1'::uuid, 'Qatar'),  -- Al Kharitiyath
    ('67574e15-1d04-5b2e-bb06-47f330eb8136'::uuid, 'Qatar'),  -- Al Markhiya
    ('aa78eff4-40f6-5e29-a27a-e7ee7124149f'::uuid, 'Qatar'),  -- Al Mesaimeer
    ('a9a5da46-9320-5d85-8608-31b7c68211c8'::uuid, 'Qatar'),  -- Al Rayyan 2
    ('964288f9-8b5d-5274-ab18-54aca74c0229'::uuid, 'Qatar'),  -- Al Waab
    ('f6d9ef05-4f13-51da-89d9-48acdfbbb674'::uuid, 'Qatar'),  -- Muaither SC
    ('7e3c52c5-c5eb-57a5-be33-531b02e8b499'::uuid, 'Qatar'),  -- Qatar U23
    ('aa6663e3-5a48-53c6-90e2-978ae5eb61f2'::uuid, 'Qatar'),  -- Shamal 2
    ('512444e1-5eaa-5777-bfd7-c9061365975f'::uuid, 'Romania'),  -- ARO Campulung
    ('33f24b90-9f0d-5b70-a9fa-6759bc7ac48d'::uuid, 'Romania'),  -- Adunatii-Copaceni
    ('5c9d976a-3682-570b-bc36-8b3f43fa04b5'::uuid, 'Romania'),  -- Agigea
    ('33f40582-f6ec-597c-b91d-50bc35d9fe8e'::uuid, 'Romania'),  -- Alexandria
    ('b7064086-ec6a-512b-a638-48a0c01e5a15'::uuid, 'Romania'),  -- Baicoi
    ('4416f074-c5da-5530-8a98-389c63592d50'::uuid, 'Romania'),  -- CS U Craiova 2
    ('38e6b2ee-dd86-59b4-86ab-a7a2ce3c9522'::uuid, 'Romania'),  -- CSM Sacele
    ('6e538ec8-2a9e-5c8f-8835-012866f5fc7f'::uuid, 'Romania'),  -- Carpati Covasna
    ('2cbbbd35-f3e8-595f-b622-3a5fd4feba06'::uuid, 'Romania'),  -- Cetatea
    ('7c9a3a0b-f4cd-5ee5-a2ca-9575810846f9'::uuid, 'Romania'),  -- Corona Brasov
    ('3526b990-db3f-5b8a-9be8-0cb9646f9f75'::uuid, 'Romania'),  -- Din. Bucuresti 2
    ('7a556a90-ac63-5724-a6f2-8d8cb5924124'::uuid, 'Romania'),  -- Dunarea Giurgiu
    ('47fd8038-c893-5d6d-b4ae-8ef7e6cf9bdd'::uuid, 'Romania'),  -- FC Bacau 2
    ('eb9e7d2a-3b9a-56a6-b4bf-b666e3373bb4'::uuid, 'Romania'),  -- FCSB 2
    ('79adc371-da62-579c-bc66-2dd77764762e'::uuid, 'Romania'),  -- Gloria Baneasa
    ('171f3bc2-29a8-52c2-b602-2218a63a9106'::uuid, 'Romania'),  -- Inter Ilfov
    ('850ef1d3-32a7-5141-b685-424bfff2035a'::uuid, 'Romania'),  -- Inter Sibiu
    ('b89a047f-e8c7-510f-906c-bac2074aceae'::uuid, 'Romania'),  -- Kids Tampa Brasov
    ('f24d4bff-bc02-5a0b-ac29-ca7301bc3627'::uuid, 'Romania'),  -- Minerul Lupeni
    ('7a57cb3c-340e-569b-a47a-f1b96ca4a0d8'::uuid, 'Romania'),  -- Mogosoaia
    ('ab69e13c-88b5-54b4-ab43-4fb38edb4b7d'::uuid, 'Romania'),  -- Olimpic Zarnesti
    ('dadb5e16-ae1b-573d-ac48-63aadd48ff9e'::uuid, 'Romania'),  -- Omega Sport
    ('57b5af00-27cc-56e7-875f-9f30b6e8b251'::uuid, 'Romania'),  -- Otelul 2
    ('33ee6434-a9ba-53ec-a9fd-eb64a7ffa7e0'::uuid, 'Romania'),  -- Oxigen Bucuresti
    ('cd58b3a4-a6ad-57be-9333-a0198274959b'::uuid, 'Romania'),  -- Politehnica Timisoara II
    ('3c303546-d820-595b-b27a-20d64897a089'::uuid, 'Romania'),  -- Portul Constanta
    ('3fa893ce-d013-5776-866d-75b9d64eb138'::uuid, 'Romania'),  -- Progresul Spartac
    ('10bfb947-718a-54c6-bb4d-78ff077ca5e9'::uuid, 'Romania'),  -- Sepsi Sf. Gheorghe 2
    ('f9f203e6-193d-5b59-9ba3-1d0978f991ff'::uuid, 'Romania'),  -- Sporting Liesti
    ('934ee328-172b-5028-9b8e-948c6e0b6009'::uuid, 'Romania'),  -- Tricolorul Breaza
    ('e4ef8a93-ac1c-53e9-acd0-ef82d4179c84'::uuid, 'Romania'),  -- Unirea Branistea
    ('894f3a89-7dd8-59d9-b2f0-61568f6e4a7b'::uuid, 'Romania'),  -- Valenii de Munte
    ('53a5362f-e612-5d1a-8be8-eb067da2f1fd'::uuid, 'Romania'),  -- Voluntari 2
    ('3ce5cfbd-e4e6-5d92-a1ca-45b631060e67'::uuid, 'Russia'),  -- Chertanovo Moscow
    ('9e7c8ab2-f24d-5f82-ba61-36c04770905b'::uuid, 'Russia'),  -- Dinamo Moscow
    ('b00339d5-7ac8-5aa3-9d00-c9318156ad49'::uuid, 'Russia'),  -- Dynamo Saint Petersburg
    ('65f680ae-20d6-5f12-850d-646c48261ddf'::uuid, 'Russia'),  -- Kaluga
    ('466f7eae-f33a-5554-8d72-333e4f3e1cf7'::uuid, 'Russia'),  -- Luki-Energiya
    ('7433066c-95cf-5297-96b0-c6262d6b9a59'::uuid, 'Russia'),  -- Murom
    ('d1dda9e9-1b6d-5894-bfbb-c8d1901c37ae'::uuid, 'Russia'),  -- Rubin Kazan
    ('2c0bbed8-c0d3-59cd-80a9-c6765548797c'::uuid, 'Russia'),  -- Volna Nizhny Novgorod
    ('289e02a5-307d-58b6-832a-442740627f66'::uuid, 'San Marino'),  -- San Marino Academy U22
    ('30e1d11e-db49-569f-88f5-24faf858abc7'::uuid, 'Saudi Arabia'),  -- Al Ahli
    ('c9f899a1-dd54-5884-8315-f536eb2eec73'::uuid, 'Saudi Arabia'),  -- Al Anwar
    ('f6ab0ac6-f35e-5e39-be37-5dd4c4b36740'::uuid, 'Saudi Arabia'),  -- Al Hilal
    ('ab1fda31-abd3-5e59-8c8f-4ae2ca7b0b2c'::uuid, 'Saudi Arabia'),  -- Al Ittihad
    ('6125a4b8-e0b7-58c2-b943-7adf60955ae1'::uuid, 'Saudi Arabia'),  -- Al Nassr
    ('287cf1ee-77c4-56ff-91d5-c70e7bf9237f'::uuid, 'Saudi Arabia'),  -- Al Qadsiah
    ('34a3297f-8e96-5008-8977-893d8848bc88'::uuid, 'Saudi Arabia'),  -- Al Taraji
    ('fa53f7c0-d0f9-58cf-981c-045d907e62ca'::uuid, 'Saudi Arabia'),  -- Al-Adalah
    ('15be7722-535d-5c77-b198-00f7201d1f4d'::uuid, 'Saudi Arabia'),  -- Al-Taawoun
    ('40249afb-a7d2-520c-88dc-49f674e2633c'::uuid, 'Scotland'),  -- Aberdeen
    ('72feb6b8-248f-55cb-9906-afc9a3c992b4'::uuid, 'Scotland'),  -- Aberdeen
    ('a7cc9689-769e-5972-8305-81a84a123c96'::uuid, 'Scotland'),  -- Aberdeen B
    ('2de4e4fd-d137-50ba-a21d-98464f9bca29'::uuid, 'Scotland'),  -- Aberdeen W
    ('8e5ec352-d791-5b9a-8e80-50bc7f42dfc8'::uuid, 'Scotland'),  -- Airdrie Ladies
    ('827ee1f9-655d-51f5-9a8a-d35fa6aa0234'::uuid, 'Scotland'),  -- Arbroath
    ('dc4d9ebc-f7d1-53f1-9dfb-bc242cd25548'::uuid, 'Scotland'),  -- Ayr United
    ('7d7ee008-fcea-53be-9f79-73630e88652d'::uuid, 'Scotland'),  -- Beith Juniors
    ('be344a2d-b3aa-5215-ab0a-dcf1c6b353f8'::uuid, 'Scotland'),  -- Bishopton
    ('0bf74139-e3da-5eac-8879-6a90e129b1c3'::uuid, 'Scotland'),  -- Bonnyrigg Rose
    ('75b4d30e-e2b3-58b1-848c-a04443d9f781'::uuid, 'Scotland'),  -- Boroughmuir Thistle
    ('73157f50-a88d-5347-9a9e-0930ee8ab922'::uuid, 'Scotland'),  -- Cambusdoon
    ('16a84fb5-5882-5905-b997-39801df0a078'::uuid, 'Scotland'),  -- Celtic
    ('410ca62a-a08a-5da6-b96d-bf0f796e7e4c'::uuid, 'Scotland'),  -- Celtic W
    ('664e752e-0cf2-5480-9939-16f3a1f71648'::uuid, 'Scotland'),  -- Civil Service Strollers
    ('0776a632-dbf6-5556-ae8e-9b0384f24ddb'::uuid, 'Scotland'),  -- Dalkeith Thistle
    ('7b70cbe7-78c6-54c3-8f9f-dc038a6cbd4c'::uuid, 'Scotland'),  -- Dryburgh Athletic
    ('9f40446a-2734-574e-9d1d-388059c508e5'::uuid, 'Scotland'),  -- Dundee FC
    ('8ee5d0c6-0c93-5d84-a957-28da657623c2'::uuid, 'Scotland'),  -- Dundee FC B
    ('47572d40-5bad-55a0-aaf1-1501d77a60ff'::uuid, 'Scotland'),  -- Dundee United (W)
    ('dc193bca-3b2c-52cc-8f1f-64804af93dd3'::uuid, 'Scotland'),  -- Dundee United B
    ('c4e36b17-39be-5567-95c2-61dde1c056a5'::uuid, 'Scotland'),  -- Dundee Utd
    ('51f01d8c-ed6a-5f9c-a185-ba86c20bf8fc'::uuid, 'Scotland'),  -- Dunipace
    ('9c60c1d6-cf6f-54cf-ba8d-ebb1d5b8752d'::uuid, 'Scotland'),  -- Dunipace
    ('7a1c72c7-e19c-5100-817d-116eae6841d2'::uuid, 'Scotland'),  -- East Fife
    ('7991d57d-944e-53ce-87e3-c3f01b590db8'::uuid, 'Scotland'),  -- Edinburgh South
    ('1a809483-6505-544f-b09b-6f7ac6bcb88b'::uuid, 'Scotland'),  -- Elgin City
    ('df8a491a-f866-5bdb-8e2c-4d6dadd4ee50'::uuid, 'Scotland'),  -- FC Kilmarnock Ladies (W)
    ('500b5dc2-5623-5603-af03-6489bcc29261'::uuid, 'Scotland'),  -- Falkirk (W)
    ('10258559-8a75-5e65-9134-368d37bbd0a4'::uuid, 'Scotland'),  -- Forfar Farmington
    ('e88950b7-4953-5cdf-b2c3-46e0e575edae'::uuid, 'Scotland'),  -- Gartcairn (W)
    ('b5ee62d9-a8f0-5e8a-ba9f-058e17461694'::uuid, 'Scotland'),  -- Glasgow City
    ('7ddf587f-7fa5-5644-bb08-ebb2e146071d'::uuid, 'Scotland'),  -- Glasgow City W
    ('d79ee14d-0b78-583b-801c-6034bc4fd053'::uuid, 'Scotland'),  -- Greenock Morton
    ('69f8705e-931b-59c8-94c3-5ea65643e53c'::uuid, 'Scotland'),  -- Hamilton Academical (W)
    ('42439bc0-60b3-58b8-870d-82cf178e85b4'::uuid, 'Scotland'),  -- Heart of Midlothian
    ('1ab5a442-2da6-54ae-bccb-9bca3a29cc3c'::uuid, 'Scotland'),  -- Heart of Midlothian B
    ('b62388f8-f157-5092-832e-9302dc13289a'::uuid, 'Scotland'),  -- Hearts W
    ('38a59f75-38d0-54ed-9f72-ff667e1651c9'::uuid, 'Scotland'),  -- Hibernian
    ('91668136-623a-560c-9b72-787f5ff5ba44'::uuid, 'Scotland'),  -- Hibernian B
    ('3122d751-9cbf-5507-98ae-82ef712ac409'::uuid, 'Scotland'),  -- Hibernian LFC
    ('8124ed08-335b-5a72-8940-9f3260e8c580'::uuid, 'Scotland'),  -- Hibernian W
    ('2b7beff4-5a30-5f0f-aa9f-2f5984461393'::uuid, 'Scotland'),  -- Hill of Beath Hawthorn
    ('d9a7e41c-6414-5ce0-98fe-567840570bab'::uuid, 'Scotland'),  -- Inverness Caledonian Thistle
    ('10b2263f-ccab-583c-94c3-ee0179342eea'::uuid, 'Scotland'),  -- Inverurie Loco Works
    ('6a82eb95-df0e-5751-9bbb-dab1f10f4c4c'::uuid, 'Scotland'),  -- Jeanfield Swifts
    ('dc6d183a-0b19-5675-9d43-f32597d47ff9'::uuid, 'Scotland'),  -- Johnstone Burgh
    ('3cd3a249-a292-5e75-bdad-cd2802e8dbc2'::uuid, 'Scotland'),  -- Kilmarnock
    ('6960f936-4edc-5b3d-b440-d0869e95dadd'::uuid, 'Scotland'),  -- Kilmarnock B
    ('44a70594-775d-5d4d-9c40-c535e8550d4e'::uuid, 'Scotland'),  -- Linlithgow Rose
    ('3cf53c28-87a0-57e2-a20f-48ae34755c4a'::uuid, 'Scotland'),  -- Livingston (W)
    ('f4c78504-b6d7-5bf2-ad88-5248e141cb5b'::uuid, 'Scotland'),  -- Montrose
    ('dc6e344e-1809-559b-a304-3c48d5b65710'::uuid, 'Scotland'),  -- Montrose W
    ('78c1c67d-6506-5be0-b86d-08314fdbc204'::uuid, 'Scotland'),  -- Motherwell
    ('8066ba65-df5c-5eb2-90c6-2c9d0fec79ba'::uuid, 'Scotland'),  -- Motherwell
    ('0e0515f7-8145-52d8-a3ee-144829164765'::uuid, 'Scotland'),  -- Motherwell B
    ('86249dfe-48f4-5716-9a2d-a7d242666d5b'::uuid, 'Scotland'),  -- Motherwell W
    ('25ff4588-19a9-5722-ad7d-4dca8579e8b2'::uuid, 'Scotland'),  -- Musselburgh Athletic
    ('3bd34cfa-453d-54a6-bc5b-afee56806a94'::uuid, 'Scotland'),  -- Partick Thistle
    ('a26e5245-7725-5668-b699-245ee2ee7f3a'::uuid, 'Scotland'),  -- Partick Thistle W
    ('4eb96772-23ea-5eda-8c24-d04cc86ae2bc'::uuid, 'Scotland'),  -- Queen of the South
    ('aa6980fa-ae92-5149-8c5a-a6bced19d3de'::uuid, 'Scotland'),  -- Queen's Park (W)
    ('0e3fed44-4e7b-53f4-8729-209114fdb12e'::uuid, 'Scotland'),  -- Rangers
    ('49f90a4d-3eb2-5bee-886b-5fbb4c5e6150'::uuid, 'Scotland'),  -- Rangers
    ('44a9f90c-966a-5a41-a796-9bec63177423'::uuid, 'Scotland'),  -- Rangers B
    ('a45a774a-e40b-590b-801c-4093d914d4e5'::uuid, 'Scotland'),  -- Rangers W
    ('28f27cec-13bc-5db2-b375-f9541f4a9354'::uuid, 'Scotland'),  -- Renfrew Ladies FC (W)
    ('7fa7e750-4c5e-5810-a887-b3728681c299'::uuid, 'Scotland'),  -- Rossvale FC
    ('a745e25a-81ae-5e25-bffd-e7c725010a11'::uuid, 'Scotland'),  -- Shetland FC
    ('e8b8398b-ee41-563c-82f7-53e34da41710'::uuid, 'Scotland'),  -- Spartans FC
    ('73072fff-5aad-5282-931f-4a9d87999139'::uuid, 'Scotland'),  -- Spartans W
    ('ca4040d4-31e5-5ad0-8cf9-5dc0de8280ce'::uuid, 'Scotland'),  -- St. Johnstone (W)
    ('3d1be1f5-1ec9-5560-82c8-6715ec7b6acc'::uuid, 'Scotland'),  -- St. Mirren
    ('01b6302a-04c5-514e-ae6c-425ae45fedda'::uuid, 'Scotland'),  -- St. Mirren B
    ('0843b292-a7ff-5b45-a34b-e58d1d3c7d04'::uuid, 'Scotland'),  -- Stenhousemuir
    ('04f97ec5-344c-5410-8455-0ce005352e6c'::uuid, 'Scotland'),  -- Stirling University
    ('e8807b81-9cad-570f-bf96-3e7f71f11d73'::uuid, 'Scotland'),  -- Stoneywood Parkvale
    ('5580b479-efcf-5478-adcb-a53ee75dbffd'::uuid, 'Scotland'),  -- Tranent
    ('d91dfa03-8f53-5144-a45f-2bcc6093c9ad'::uuid, 'Scotland'),  -- Westdyke
    ('007128c5-24b5-5ec3-ba40-fc9d171fa96a'::uuid, 'Serbia'),  -- Backa
    ('e8f2340d-3278-504b-aef0-b15c2130f554'::uuid, 'Serbia'),  -- Dinamo Pancevo
    ('81385de7-2838-582a-a26d-8542de56de8a'::uuid, 'Serbia'),  -- FAP
    ('a547dd5b-af0a-5878-bd00-ba7c818bcc85'::uuid, 'Serbia'),  -- Gradnulica Zrenjanin
    ('699b3bf4-6d69-51a8-9131-28192854f800'::uuid, 'Serbia'),  -- Hajduk Divos
    ('736e1b68-faaf-5b81-bda1-8b50477712bb'::uuid, 'Serbia'),  -- Index
    ('92d69c4a-756c-549b-95c8-f51817af66d1'::uuid, 'Serbia'),  -- Jedinstvo SP
    ('54a7ac86-e156-5cf2-a584-7bac3ff3a06e'::uuid, 'Serbia'),  -- Kabel Novi Sad
    ('9b8cdb39-ec0a-5e14-867e-802be1e58d6d'::uuid, 'Serbia'),  -- Mladost Apatin
    ('befe93a9-9003-5f99-ad72-b5d6849902a6'::uuid, 'Serbia'),  -- Mladost Backi Jarak
    ('a1a116fe-b877-50e0-9724-c2c4a870a7be'::uuid, 'Serbia'),  -- Sloboda DT
    ('5707a3ee-81f1-5b13-8a13-6192077b7fdc'::uuid, 'Serbia'),  -- Sloga Conoplja
    ('492ec5a6-a817-5739-8324-04778ed4eab9'::uuid, 'Serbia'),  -- Sloven Ruma
    ('3ee1a13f-6ebc-5aad-8409-25bcc83a82ab'::uuid, 'Serbia'),  -- Veternik
    ('08ccf0e2-915d-57c0-b2a9-e2816e341241'::uuid, 'Serbia'),  -- Vrbas
    ('59782c0d-9df4-5c0f-9ad1-29138ba6c6a8'::uuid, 'Serbia'),  -- Zeleznicar Indjija
    ('eda3c22f-3c7f-58ac-8e9d-15fb21dc984c'::uuid, 'Sierra Leone'),  -- Bai Bureh Warriors
    ('43e71e56-a2a1-5e35-84a4-6cc79016d4df'::uuid, 'Sierra Leone'),  -- Bhantal
    ('45560d6f-948f-54d9-9dd8-c333c4182948'::uuid, 'Sierra Leone'),  -- Bo Rangers
    ('b6f51ad1-8e2a-5b62-b05e-c714132f4755'::uuid, 'Sierra Leone'),  -- Bullom Stars
    ('526a298c-ef08-591c-9c9b-6f64c5950fb3'::uuid, 'Sierra Leone'),  -- Diamond Stars
    ('b82b98e4-17aa-50a3-9b06-832864aa77de'::uuid, 'Sierra Leone'),  -- East End Lions
    ('e09e6630-9baf-53bc-b7a8-c7e236590557'::uuid, 'Sierra Leone'),  -- Kallon
    ('2422b013-8441-58ea-a81b-a7e39ba7a51d'::uuid, 'Sierra Leone'),  -- Kamboi Eagles
    ('c91de181-1542-5404-8fd1-2f36564b708a'::uuid, 'Sierra Leone'),  -- Mighty Blackpool
    ('a0fdb9e7-53cf-5971-9212-ae3ebc14e51b'::uuid, 'Sierra Leone'),  -- Old Edwardians
    ('09dba406-af6b-57e4-9a39-72eeae7a687c'::uuid, 'Sierra Leone'),  -- Ports Authority
    ('e5295bca-65ed-59b8-91ce-889845a07aa2'::uuid, 'Sierra Leone'),  -- Star Sport Academy
    ('4452be5c-8b73-5499-b201-0195b3579b32'::uuid, 'Sierra Leone'),  -- Waterloo
    ('fa80fadf-0fd1-50db-9854-02992b870008'::uuid, 'Sierra Leone'),  -- Western United
    ('dc051e90-93b0-5486-9ffe-2d99ecf402b3'::uuid, 'Sierra Leone'),  -- Wilberforce Strikers
    ('c6911c2c-31fd-5276-a148-b24727d1fb96'::uuid, 'Sierra Leone'),  -- Wusum Stars
    ('21d53c3c-3313-5a37-8b55-73d9e62e175a'::uuid, 'Singapore'),  -- Balestier Khalsa II
    ('bb341786-9d4c-5b5c-9edd-281bf05fbe73'::uuid, 'Singapore'),  -- Hougang II
    ('8da10480-5349-50d9-bde6-330ab2c5960a'::uuid, 'Singapore'),  -- Tampines II
    ('1dc07134-2f18-5f27-bf39-33ea8a7b7c4c'::uuid, 'Singapore'),  -- Tanjong P. II
    ('48d0b557-6f6a-5549-8a32-2c3bb863bd34'::uuid, 'Slovakia'),  -- Brezno
    ('ac0a7b62-8725-5882-a435-7e7929275ab5'::uuid, 'Slovakia'),  -- Druzstevnik Breznica
    ('2b9193a5-c4b9-518a-8afe-b781655bac18'::uuid, 'Slovakia'),  -- Druzstevnik Latky
    ('fa56ca17-73ed-591e-aff5-a45d59777406'::uuid, 'Slovakia'),  -- Dubnica
    ('d6875c12-8809-5b51-875b-c8578515446f'::uuid, 'Slovakia'),  -- Duslo Šaľa
    ('e3ac81df-1fb6-59d7-97ff-66413f8bc161'::uuid, 'Slovakia'),  -- Dvorniky Vcelare
    ('43a64def-fec6-5a82-bfa0-f761ff928b8f'::uuid, 'Slovakia'),  -- FC Petržalka 1898
    ('af70a9e2-23db-59c4-aa52-406d1e7972b1'::uuid, 'Slovakia'),  -- FK 05 Levoca
    ('3dab8fba-c0ab-5e11-9281-d65b6202ee19'::uuid, 'Slovakia'),  -- FK Poprad
    ('e09b6db7-73c0-57e7-a85b-8cf88811cadc'::uuid, 'Slovakia'),  -- FK Senica
    ('8c9ac444-c331-5c93-8e4a-53cdf5d413fb'::uuid, 'Slovakia'),  -- FK Čadca
    ('4cf44647-f4ea-595f-addf-d176d878e8d7'::uuid, 'Slovakia'),  -- FTC Fiľakovo
    ('fc983135-9dff-5bf6-b095-13dc0d1a3aa7'::uuid, 'Slovakia'),  -- Harichovce
    ('d414e29e-ed8e-548b-8ad3-43aafeb05e28'::uuid, 'Slovakia'),  -- Inter Bratislava
    ('0fc6674f-1c88-526b-b9cc-b033871a878d'::uuid, 'Slovakia'),  -- Kežmarok
    ('f32e33a3-c52f-51da-a37a-eb9d09048ea2'::uuid, 'Slovakia'),  -- MFK Bytca
    ('9f8414a9-f43b-5b55-8e64-07bdb724b7c0'::uuid, 'Slovakia'),  -- MFK Nová Bana
    ('3795700c-ac3b-522f-afaf-4865af8b14a5'::uuid, 'Slovakia'),  -- MFK Spartak Medzev
    ('62e0a1ed-fbb3-5f7a-810e-95b5a548c127'::uuid, 'Slovakia'),  -- MFK Zvolen
    ('d5a985ca-c9e5-534c-8a30-37de5376afbc'::uuid, 'Slovakia'),  -- Malacky
    ('5e61448e-cd58-50bd-887d-1964f1640fbf'::uuid, 'Slovakia'),  -- MŠK Spisske Podhradie
    ('19f794cb-0df5-5004-ab8f-c11b44e02a6b'::uuid, 'Slovakia'),  -- MŠK Tesla Stropkov
    ('c02513fc-f0a2-5ec9-8b02-5f1a124ea528'::uuid, 'Slovakia'),  -- NSK 1922 Bratislava
    ('ec1abd75-ad15-5e0c-8f0c-1412b22ed3b4'::uuid, 'Slovakia'),  -- Nitra
    ('91520a45-69bc-5a34-8dcd-632d15e9deb5'::uuid, 'Slovakia'),  -- Nová Dedinka
    ('561e9bfb-62d9-5727-9c58-2b9fe30ef999'::uuid, 'Slovakia'),  -- Nové Mesto
    ('bba178a4-629a-5e88-ab14-46dab1b6e2cd'::uuid, 'Slovakia'),  -- Námestovo
    ('d21a62cb-8d98-5400-b3e0-291b5e12e1b9'::uuid, 'Slovakia'),  -- OFK Dunajska Luzna
    ('cf59bcd4-79d7-5f66-a89f-bff7926c6d3f'::uuid, 'Slovakia'),  -- OSK Trencianske Stankovce
    ('df0121c5-a2ab-5d87-80a7-031e325cafeb'::uuid, 'Slovakia'),  -- Olympia Bobrov
    ('c6194cfe-032c-5487-8517-75c8fb29c785'::uuid, 'Slovakia'),  -- PFK Piešťany
    ('7247841b-9407-5be6-bb4a-8671cea05b5a'::uuid, 'Slovakia'),  -- Pohronie
    ('e8ac0da9-3bda-5e7f-b4e1-541be82dd54e'::uuid, 'Slovakia'),  -- Púchov
    ('49d8cd02-a2e4-5c04-9df1-3a7450d2360f'::uuid, 'Slovakia'),  -- Rimavská Sobota
    ('4c1b66c2-cb74-5fb4-8971-9b2dd114a17b'::uuid, 'Slovakia'),  -- SK Badin
    ('7c94216c-3e74-5d34-a32e-abff0ad40fea'::uuid, 'Slovakia'),  -- SK Blava 1928
    ('ee8313ad-f783-5fd3-8bc8-a6c7825e44e1'::uuid, 'Slovakia'),  -- SK Javornik Makov
    ('d894bc1e-0bb4-5ad3-b564-b52d9e5e8cdd'::uuid, 'Slovakia'),  -- SK Nacina Ves
    ('6ce1823d-eb8b-5738-88f1-188a10755c64'::uuid, 'Slovakia'),  -- SK Sasova
    ('b00c581e-b23e-5619-bcbd-defc3365368e'::uuid, 'Slovakia'),  -- SK Surany
    ('240af12d-1433-57fb-bada-d8fe72085b0e'::uuid, 'Slovakia'),  -- Senec
    ('f8fa6da8-4c7f-5b22-b599-ef07f59aa9c5'::uuid, 'Slovakia'),  -- Slovan Kendice
    ('85204831-0502-5e38-acbc-901a9b536327'::uuid, 'Slovakia'),  -- Slovan Magura Vavrecka
    ('db943a63-a222-58c9-95f0-85403f281369'::uuid, 'Slovakia'),  -- Slávia TU Košice
    ('9068d1ff-3b95-5092-8d64-d4c0e95e0a5a'::uuid, 'Slovakia'),  -- Soporna
    ('42536cd9-9a5c-51b7-b15f-f07faa0b723a'::uuid, 'Slovakia'),  -- Stará Ľubovňa
    ('a833abdf-99ff-5cea-9459-d6f6e22a261b'::uuid, 'Slovakia'),  -- Svaty Jur
    ('42db35b5-2570-5fe2-ae22-142de1bf7937'::uuid, 'Slovakia'),  -- TJ Druzstevnik Veľké Ludince
    ('4cb31ed7-6ff3-5660-b7f1-1fca5603254b'::uuid, 'Slovakia'),  -- TJ Gabčíkovo
    ('961bb855-cfa7-5cc4-b15a-2f48ca9f61ce'::uuid, 'Slovakia'),  -- TJ Jasenov
    ('957617b7-4f9e-5ed1-b95b-e20b7dcb1d57'::uuid, 'Slovakia'),  -- TJ Jednota Bánová
    ('dfb5acb8-c70c-58a5-ad91-d05fd2666157'::uuid, 'Slovakia'),  -- TJ Kostolne Kracany
    ('e8efd8e5-0c0d-512b-b106-b4194bfea6fc'::uuid, 'Slovakia'),  -- TJ Partizán Lubela
    ('d71d5f3c-0a56-5ddf-bdc8-2b979274ead2'::uuid, 'Slovakia'),  -- TJ Partizán Osrblie
    ('0f2671ea-a787-533c-a7a0-a7115e5fcc00'::uuid, 'Slovakia'),  -- TJ Slovan Brvniste
    ('128a105c-e412-59af-8371-4b5f2c2a698f'::uuid, 'Slovakia'),  -- TJ Slovan Kosecke Podhradie
    ('db8fba49-5583-564d-9845-1742de5ff4ac'::uuid, 'Slovakia'),  -- TJ Sokol Medzibrod
    ('e622f55e-8b9f-5ee3-9f1d-1a484747c2e9'::uuid, 'Slovakia'),  -- TJ Sokol Zubrohlava
    ('b50da1f4-6ee0-5698-b5fa-390fab43871d'::uuid, 'Slovakia'),  -- TJ Spartak Kvasov
    ('a23c361c-ff49-50d1-b07a-e83a4354c4dd'::uuid, 'Slovakia'),  -- TJ Tatran Krásno nad Kysucou
    ('724d6a66-488e-52d0-86f4-18b2ea3a8231'::uuid, 'Slovakia'),  -- TJD Pribelce
    ('e3a44d20-0d55-56d0-940e-0b8b48fd3852'::uuid, 'Slovakia'),  -- Tomasov
    ('0c2c63c2-4193-5099-a3a5-215bf8007569'::uuid, 'Slovenia'),  -- Aluminij W
    ('61ec5de0-54dd-5deb-8b42-399d24cfe7c0'::uuid, 'Slovenia'),  -- Gorica
    ('2eda8666-2907-5b3b-b345-26bdbccc58ca'::uuid, 'Slovenia'),  -- Malecnik W
    ('39238454-f480-5938-b102-a6411737fdd7'::uuid, 'Slovenia'),  -- Primorje W
    ('15df8b63-e352-5305-a9ba-5b3272fb3ebb'::uuid, 'Slovenia'),  -- Radomlje W
    ('ea885d9e-c318-5cf5-ad0b-fb4d531f191f'::uuid, 'Slovenia'),  -- Rogaška
    ('009d8bc2-c905-54ca-b71b-b2ea95b3af80'::uuid, 'Slovenia'),  -- Tabor
    ('5a74889e-5e5e-5f63-8c07-47dc7f4163d8'::uuid, 'South Korea'),  -- Chungbuk Cheongju
    ('93e7391e-a965-5a4b-a3f0-2a44956dd106'::uuid, 'South Korea'),  -- Gwangju FC
    ('eed53b2b-d3fe-56f9-aa34-fe0ecf0607ad'::uuid, 'South Korea'),  -- Gwangju FC
    ('505bff59-8492-5f37-8feb-88935853c283'::uuid, 'South Korea'),  -- Ulsan HD FC
    ('5008b86d-5f7a-5c66-bae9-b65e04f8248b'::uuid, 'Spain'),  -- Alaves
    ('c269e190-b6ec-51ac-8ceb-602facc6f801'::uuid, 'Spain'),  -- Albacete W
    ('81086970-a838-5f4e-ad54-48eb1856b8aa'::uuid, 'Spain'),  -- Alhama W
    ('52b34ddf-0891-523f-bb61-7bd9d6f3c634'::uuid, 'Spain'),  -- Anaitasuna FT
    ('105536ab-e0a2-51e0-832a-53da094ff464'::uuid, 'Spain'),  -- Argual W
    ('b4bf03df-f20c-5179-a324-b9d7b6dc20cf'::uuid, 'Spain'),  -- Ath Bilbao
    ('b4d82036-94df-54bc-8075-2ff460be3ec1'::uuid, 'Spain'),  -- Athletic Bilbao B W
    ('d1f51cb6-1adb-50f9-8579-40adffacf5aa'::uuid, 'Spain'),  -- Atl. Madrid B W
    ('5d58207b-2092-5fc8-bed0-994f2b459dac'::uuid, 'Spain'),  -- Atl. Onubense
    ('2cb8e30c-9a9c-55f2-b8e8-c205987debe4'::uuid, 'Spain'),  -- Atletico Calatayud
    ('b03d7187-d788-586c-bf7e-6b883b41aa49'::uuid, 'Spain'),  -- Atletico Madrid C
    ('9b8fb1c1-8933-51d9-9af5-b94b894316b3'::uuid, 'Spain'),  -- Atletico Melilla CF
    ('c55bc85b-b218-56f2-914f-c4b62d7fd363'::uuid, 'Spain'),  -- Atletico Sanluqueño CF
    ('e9af51ac-5b45-506a-b964-c01a65eb76ce'::uuid, 'Spain'),  -- Atlético Madrileño
    ('b971c0c6-a56f-5f83-ae54-8508afe6dc18'::uuid, 'Spain'),  -- Auriense
    ('461bfe63-a05e-559e-a734-4bc13641c455'::uuid, 'Spain'),  -- Barcelona B W
    ('72aa4f4c-4920-52cc-96d9-b111bad80f75'::uuid, 'Spain'),  -- Barça Atlètic
    ('ace1f345-2c41-5f5d-8b42-7fa228a936d4'::uuid, 'Spain'),  -- Betis Deportivo Balompie
    ('ec58c402-d633-564a-9987-bfebdc6070ec'::uuid, 'Spain'),  -- Burgos CF B
    ('572b1e74-d04c-551e-901e-566f5569999a'::uuid, 'Spain'),  -- CA Osasuna W
    ('a1f2d340-e44e-582e-b73e-5c3828029282'::uuid, 'Spain'),  -- CD Arenteiro
    ('190ab1fd-20be-5554-bda9-b2ae4e514d7c'::uuid, 'Spain'),  -- CD Baztán
    ('dc85142c-38b7-5b67-a323-c9a77618cdb1'::uuid, 'Spain'),  -- CD Ceuta 6 de Junio
    ('7de97ddf-02b5-56a0-abc6-170e6de5bf59'::uuid, 'Spain'),  -- CD San Jose Soria
    ('7a8ffe40-4c31-57fa-a57c-8e7ee6a1f735'::uuid, 'Spain'),  -- CD Tedeon
    ('130c0994-3412-5abb-a7ee-4a074b7dab92'::uuid, 'Spain'),  -- CDA Águilas FC
    ('2d37c208-474e-5ad9-ada8-4c5c998c0bee'::uuid, 'Spain'),  -- CE Europa
    ('e6196525-c5ed-587d-93f4-c39b75e8005f'::uuid, 'Spain'),  -- CE Manresa
    ('6a9799d6-178a-5c24-b565-b3ea58abefe4'::uuid, 'Spain'),  -- CP Talayuela
    ('ef2e08db-58ed-5090-8a77-2372a621f7c8'::uuid, 'Spain'),  -- CS Puertollano
    ('332ce9af-a13d-5f75-8ea4-caf98841a7ae'::uuid, 'Spain'),  -- Cacereno W
    ('4a832df7-92d8-5d82-b06b-73426dea9696'::uuid, 'Spain'),  -- Celta Fortuna
    ('a5d4d559-9bda-57bf-b030-535dcb4c5338'::uuid, 'Spain'),  -- Celta Fortuna
    ('b9203f6b-dca9-51ff-b54f-37c0041ebc3f'::uuid, 'Spain'),  -- Celta Vigo W
    ('553c1de1-3a90-5194-a994-c3ce9115ee09'::uuid, 'Spain'),  -- Dep. Fabril
    ('e9d6e83c-1750-5936-84a3-e5cb2a7fe4d5'::uuid, 'Spain'),  -- Deportivo A Coruña
    ('4bbcc8fc-8d82-5070-b734-439a2099d41d'::uuid, 'Spain'),  -- Elche
    ('06ce56fa-3fdd-509b-84f2-b5c2e80747a4'::uuid, 'Spain'),  -- Elche Ilicitano
    ('59414a9f-5a44-5ec5-b21d-32745e53dfb5'::uuid, 'Spain'),  -- Espanyol
    ('72bacff2-781c-53fa-b65e-cc4274fec0a4'::uuid, 'Spain'),  -- Extremadura W
    ('8569b688-a064-5004-8c5b-1a1ad4abf18b'::uuid, 'Spain'),  -- Girona
    ('47398ec0-7492-53a2-8cbd-4ecca737940f'::uuid, 'Spain'),  -- Gran Pena
    ('11689a36-0cb3-5e2d-8b73-a50113f4ad35'::uuid, 'Spain'),  -- Granada (W)
    ('2ad8a182-4434-556a-85f8-787af778f454'::uuid, 'Spain'),  -- Granada CF W
    ('31d56236-b9ba-56bc-8e61-d881314a4ddf'::uuid, 'Spain'),  -- Ilicitano
    ('e8ead8b8-8759-5a39-8087-53ec05dad15d'::uuid, 'Spain'),  -- Levante
    ('9cd1ed53-bfb5-5c6d-b5a6-3f329fcee1db'::uuid, 'Spain'),  -- Levante W
    ('18e31cf4-cf0e-5991-a5b4-4548de177cd5'::uuid, 'Spain'),  -- Malaga
    ('e140cc08-acc8-5744-b570-44e6361e7d33'::uuid, 'Spain'),  -- Malaga Juniors
    ('76343634-495a-5361-94cd-83fdb012d54b'::uuid, 'Spain'),  -- Murcia B
    ('43b6eb61-fa4e-5092-9f93-e2a21fe521cf'::uuid, 'Spain'),  -- Málaga
    ('281864d2-db7a-5da5-ae22-d4c16e8eba81'::uuid, 'Spain'),  -- Noja
    ('daac12be-e468-513c-b4ad-b637e9ce28e7'::uuid, 'Spain'),  -- Osasuna
    ('a6be006d-fc46-5bcf-97c1-42846f37b9fc'::uuid, 'Spain'),  -- Pamplona
    ('3c35964b-45a7-5222-96ea-945a580d5df7'::uuid, 'Spain'),  -- Peña Dep. Santa Eulalia
    ('db5c7ce8-ae5b-5b57-8c0a-bc22485464ea'::uuid, 'Spain'),  -- Puertollano C.F.
    ('004a46e0-c998-50a9-9ca4-b09a5530005a'::uuid, 'Spain'),  -- RC Deportivo Fabril
    ('ef724bb5-b301-58b4-85e4-02614804d6dd'::uuid, 'Spain'),  -- RS Gimnástica
    ('5717084b-f1c1-527c-a72b-710c623dcf32'::uuid, 'Spain'),  -- Rayo Cantabria
    ('e54e9d58-b268-5631-a542-55bee88eb3f9'::uuid, 'Spain'),  -- Rayo Cantabria
    ('4a5b2d1a-0ebe-57b9-a84e-e230130ed5b2'::uuid, 'Spain'),  -- Rayo Vallecano
    ('18d96961-894d-5879-a186-e4bf6be7f7b4'::uuid, 'Spain'),  -- Real Betis
    ('05511bcc-a076-529a-a6a6-61f969137569'::uuid, 'Spain'),  -- Real Madrid B W
    ('b75964bf-9bb6-50df-8ca8-602b84e50825'::uuid, 'Spain'),  -- Real Madrid C
    ('5fabb085-d380-5e10-afad-73433bfa0cf2'::uuid, 'Spain'),  -- Real Madrid Castilla
    ('5b67de94-425c-53a8-8740-51abaf8b0dd4'::uuid, 'Spain'),  -- Real Oviedo
    ('b8a4be98-bb7c-5794-a076-8012cc961066'::uuid, 'Spain'),  -- Real Sociedad
    ('21be312c-6a19-5ac9-a34c-65c3ed1e8fb9'::uuid, 'Spain'),  -- Real Sociedad B W
    ('ce92d8b3-2353-503d-b08f-96c3515db2d8'::uuid, 'Spain'),  -- Real Union W
    ('a3bd61c9-c72a-5672-90e1-f53ea0086003'::uuid, 'Spain'),  -- Real Valladolid
    ('7832b868-d15d-5d7f-bf1d-7cc245bb6488'::uuid, 'Spain'),  -- Real Zaragoza
    ('25081113-c70e-52da-8f25-d8adc8a1c854'::uuid, 'Spain'),  -- Reus
    ('4ea211a1-f995-5b54-a853-d3955d1e0d3d'::uuid, 'Spain'),  -- Ribadesella CF
    ('74f66958-f9c0-5aa5-b9bc-1083959c41cb'::uuid, 'Spain'),  -- SD Tarazona
    ('bc0f08c4-99ae-5c4b-9e8a-04f21179c4a0'::uuid, 'Spain'),  -- San Sebastian de los Reyes
    ('a25e4c15-b4b0-52d5-8086-0751bb37c329'::uuid, 'Spain'),  -- Sevilla
    ('dbf225a7-9b6d-5f52-ba3b-0aacc4442fb9'::uuid, 'Spain'),  -- Sevilla
    ('ab857ab0-929a-5af5-817e-d005382c90e8'::uuid, 'Spain'),  -- Sevilla FC B
    ('4169c748-e6bb-5bd8-b6e8-05fdc34b8c6b'::uuid, 'Spain'),  -- Sporting de Alcazar
    ('c4e13679-5f67-547c-aeed-f19518c006cf'::uuid, 'Spain'),  -- Tavernes de la Valldigna
    ('89e0fb98-9494-500a-bc2f-52189d619bd5'::uuid, 'Spain'),  -- Tenerife B W
    ('51c4fb7c-6130-538e-965d-05e8b42e8129'::uuid, 'Spain'),  -- UB Lebrijana
    ('a6eab65e-3248-58c7-8939-57a0aaecd8cd'::uuid, 'Spain'),  -- UD Maracena
    ('fa83a367-6120-5ead-932d-7017c7950b9f'::uuid, 'Spain'),  -- UD Pinatar
    ('bb40f438-948d-56dd-8576-8023e0d704a6'::uuid, 'Spain'),  -- UE Olot
    ('aebbc68b-96c8-5d05-88dd-4887dc79714c'::uuid, 'Spain'),  -- Valladolid Promesas
    ('3843e9e1-d907-5849-a656-650c483b5ae6'::uuid, 'Spain'),  -- Villarreal W
    ('3d408e1b-7919-55e6-95b7-dfd5e4ef5673'::uuid, 'Spain'),  -- Xerez D.F.C.
    ('81119ccd-c661-58b8-8678-124d3ba93dba'::uuid, 'Sri Lanka'),  -- Blue Star
    ('a20b45f6-a996-5ac9-88dd-e57a06e36020'::uuid, 'Sri Lanka'),  -- Colombo
    ('74034866-0e26-56a7-b692-36cb22226693'::uuid, 'Sri Lanka'),  -- Red Star
    ('e87605bf-d7fd-53af-9c94-5b597e8cfb34'::uuid, 'Sri Lanka'),  -- Renown
    ('d46cf147-cc3f-5196-b9e0-0de415ca27ca'::uuid, 'Sri Lanka'),  -- Sea Hawks
    ('e9b4447f-9f4d-51d2-a8a6-960ca440c386'::uuid, 'Sri Lanka'),  -- UP Country Lions
    ('dcb3adf5-a275-56fb-8441-dc83ef128c4a'::uuid, 'Sudan'),  -- Ahli Khartoum
    ('30dbc6c6-eeb8-5681-90d6-230b82de6a6b'::uuid, 'Sudan'),  -- Al Ahli Obied
    ('11b74fcc-51fb-5f48-a7b6-d7a98f782356'::uuid, 'Sudan'),  -- Al Fajr
    ('1c3fac70-66f9-5717-9169-9eb415375ed9'::uuid, 'Sudan'),  -- Al Hilal Karima
    ('5043a825-c439-51a0-9ca9-a122b6cbb9d4'::uuid, 'Sudan'),  -- Al Hilal Omdurman II
    ('eaf5af8d-4ca6-50dd-b7ff-09bbc190046f'::uuid, 'Sudan'),  -- Al Mergheni
    ('094ecc08-04cf-5c05-aa84-f90ff4a34f7c'::uuid, 'Sudan'),  -- Al Merreikh Obeid
    ('06f5bc73-b5ec-5abe-b5f3-e24a6e19b34c'::uuid, 'Sudan'),  -- Al Rabita Alsaleem
    ('93ac7ca3-dafc-5db3-a232-f6e3e1a7a57e'::uuid, 'Sudan'),  -- Al Shabab Al Managil
    ('377f71aa-f7f6-55b6-a323-7d6650d4ffa5'::uuid, 'Sudan'),  -- Al Taqadom
    ('a81d66ae-8d39-5cde-a13f-e422533d17ed'::uuid, 'Sudan'),  -- Al Wadi
    ('338e3e12-d067-549d-9c19-2635950f5f8a'::uuid, 'Sudan'),  -- Alfalah Atbra
    ('f1891b3a-159f-59cd-83bf-b54dd86a9659'::uuid, 'Sudan'),  -- Dabrosa Halfa
    ('fba80f35-a07a-5245-9f0d-7c741265383e'::uuid, 'Sudan'),  -- Haidob Al Nuhod
    ('5cf2a03e-ca52-513c-8804-e72fe204af51'::uuid, 'Sudan'),  -- Hilal Alsahil
    ('5917339f-15c0-5010-9a75-24151849acd3'::uuid, 'Sudan'),  -- Hilal El-Fasher
    ('a35707f1-a092-5a36-991a-6a25b870761b'::uuid, 'Sudan'),  -- Kober
    ('44867d22-6ab2-5098-a94e-2cdfa9f533d2'::uuid, 'Sudan'),  -- Madani
    ('22f32cc0-d039-53aa-83fb-b3f4b7a1f7f0'::uuid, 'Sudan'),  -- Merikh Kosti
    ('8573a3bd-94da-5adb-ade3-bb36588bc2be'::uuid, 'Sudan'),  -- Rabita Kosti
    ('7396ab4c-31f8-5a42-8612-43aa17685e57'::uuid, 'Sudan'),  -- Zamala Ruwaba
    ('d1ee9670-c9b3-5a9b-90b1-ff28569f220c'::uuid, 'Sweden'),  -- Akropolis IF
    ('ff5371d1-79d3-5956-9981-37355e69aca2'::uuid, 'Sweden'),  -- Djurgården
    ('8984e0f5-3d3f-5736-adce-3106be6db1a6'::uuid, 'Sweden'),  -- Eskilsminne IF
    ('ed141dc0-603a-556f-8b73-47a5d4d07bec'::uuid, 'Sweden'),  -- Halmstads BK
    ('a1519892-ed9d-52ef-85c5-76bef3ab15d0'::uuid, 'Sweden'),  -- Hammarby
    ('5ccfba4d-0f58-5258-9b5a-2d5999a68534'::uuid, 'Sweden'),  -- Hammarby TFF
    ('9cbf1694-ec1a-51ff-ae9d-c085e5b64029'::uuid, 'Sweden'),  -- Häcken
    ('f71afa6b-3ada-55ac-b40d-6f849f4c1a51'::uuid, 'Sweden'),  -- IFK Stocksund
    ('75fbd002-90c2-50d8-aed2-4b70160c8385'::uuid, 'Sweden'),  -- Karlbergs BK
    ('6b814a9b-74ac-5697-ae17-a06f16cbdb27'::uuid, 'Sweden'),  -- Kristianstad FC
    ('860f3403-a471-51e7-84a6-12213b6ee9a6'::uuid, 'Sweden'),  -- Laholms FK
    ('79048db3-6e8c-589d-a2fb-3d22777888ed'::uuid, 'Sweden'),  -- Lunds BK
    ('d57cb538-bc17-50d2-8f3c-583e5befbfd1'::uuid, 'Sweden'),  -- Malmö FF
    ('496a7578-0be2-51f4-b4f2-a09b205374cd'::uuid, 'Sweden'),  -- Nordic United FC
    ('ca239951-50c7-5364-a23c-2f80c95087cd'::uuid, 'Sweden'),  -- Sandvikens IF
    ('094951b1-822d-543b-b182-8279601554f6'::uuid, 'Sweden'),  -- Sollentuna FK
    ('a8a61024-e13b-537e-9852-3cf630c9b3dd'::uuid, 'Sweden'),  -- Trollhättan FC
    ('4455d1ad-2a60-5823-8ac6-8f33afbe93da'::uuid, 'Sweden'),  -- Tvååkers IF
    ('2f3b6ba5-855c-5a6b-a130-c054d2385b1f'::uuid, 'Sweden'),  -- Vasalunds IF
    ('dd27afe4-e3da-5dff-b2e7-b028bea0c191'::uuid, 'Sweden'),  -- Åtvidaberg
    ('a1853aa9-a18b-57d6-b87e-a2ae986f7647'::uuid, 'Switzerland'),  -- AC Taverne
    ('30f9f8af-5cf0-54ba-a4b5-86f2f5009d18'::uuid, 'Switzerland'),  -- Basel
    ('2b6cf1d9-b7fb-588e-9038-13d1960991dc'::uuid, 'Switzerland'),  -- Bulle
    ('f6240dca-02f8-56cb-8cb6-587ed09a40e5'::uuid, 'Switzerland'),  -- Cham
    ('61df4dd2-eb2e-5ce7-9d61-01351a20ff05'::uuid, 'Switzerland'),  -- FC Grenchen
    ('5f646e93-a733-57ae-9ca8-30e10127b4fa'::uuid, 'Switzerland'),  -- FC Köniz
    ('1f84928c-77ca-5312-9f6f-0fd875798d2e'::uuid, 'Switzerland'),  -- FC Langenthal
    ('e7c098f7-46fe-5b84-ab53-3c17bca937e4'::uuid, 'Switzerland'),  -- FC Winkeln SG
    ('0bc923ac-7092-5a19-9cf3-818b7fe0c6f3'::uuid, 'Switzerland'),  -- Grasshopper
    ('fe9a2901-9c3f-58e7-b9bd-b234ba8b53ac'::uuid, 'Switzerland'),  -- Old Boys
    ('a0068242-3c71-5fd2-9219-be0b6278729d'::uuid, 'Switzerland'),  -- Pully Football
    ('5f2c26e0-8228-5742-8a72-804e9b96c543'::uuid, 'Switzerland'),  -- Rotkreuz
    ('51876d7d-a0c6-5949-83f1-6196d9efe9f5'::uuid, 'Switzerland'),  -- SC Brühl
    ('b22e9738-d58d-5924-abec-f4d52a609168'::uuid, 'Switzerland'),  -- Schaffhausen
    ('eb568b4a-9111-5f40-903e-c61726a43dc4'::uuid, 'Switzerland'),  -- Young Boys
    ('5412bed1-6c49-520c-8daa-639e10111b44'::uuid, 'Tanzania'),  -- Biashara Mara United
    ('f2052e41-110f-5075-9f60-86d39e914b5c'::uuid, 'Tanzania'),  -- Dodoma Jiji
    ('42d99fca-ea75-5b9c-9f7d-219d35edb6be'::uuid, 'Tanzania'),  -- Gwambina FC
    ('9406c55a-e604-56e1-ae98-044f0ffd9a61'::uuid, 'Tanzania'),  -- KenGold
    ('8664c027-4839-5a3b-b5b3-80f83a78e46e'::uuid, 'Tanzania'),  -- Kinondoni MC
    ('2bac9cfd-61b8-52bc-b135-9296f8740047'::uuid, 'Tanzania'),  -- Mbeya Kwanza FC
    ('3e884c24-5424-5394-9cb9-1df4c4047116'::uuid, 'Tanzania'),  -- Mtibwa Sugar
    ('836a6da5-f2a0-5480-b34d-2fa0a159e9c3'::uuid, 'Tanzania'),  -- Mwadui
    ('de59eed6-e631-5429-9307-673eae17dd91'::uuid, 'Tanzania'),  -- Ruvu Shooting
    ('e2948fda-06c3-5e2a-b175-9e13d9af4376'::uuid, 'Tanzania'),  -- TRA United
    ('e6ba4d29-c0b7-52bb-bb8c-85e003477818'::uuid, 'Tanzania'),  -- TRA United
    ('df34eda5-644e-50c9-814d-db26187b7ee4'::uuid, 'Tanzania'),  -- Tanzania Prisons
    ('7f617a51-48cf-5a6d-b7af-7293c131bdd9'::uuid, 'Thailand'),  -- Ayutthaya FC
    ('9fae6704-d04c-56ae-bc0c-bf44db2ec0d2'::uuid, 'Thailand'),  -- Banbueng FC
    ('b1d1c27c-bc23-5a45-8a4d-7faf6d527338'::uuid, 'Thailand'),  -- Bangkapi
    ('c0af19bd-ad1d-5bc9-b276-7dd993e029b7'::uuid, 'Thailand'),  -- Bangsaen FC Saensuk
    ('7244e185-c223-58bf-a16b-54500dac3f6b'::uuid, 'Thailand'),  -- Burapha United
    ('f1cdd41f-3eb5-5932-a6a6-95618d7e4d91'::uuid, 'Thailand'),  -- Burapha United
    ('85aa87b8-c607-5fc1-aee2-0867db87eb56'::uuid, 'Thailand'),  -- Cha Choeng Sao
    ('8369efec-0056-5b49-90ab-9403ab9fee91'::uuid, 'Thailand'),  -- Chiangmai FC
    ('42bedd20-0f12-50fc-8db0-940a89bf0a1f'::uuid, 'Thailand'),  -- Chumphon United
    ('c8a5bfb3-2396-5baa-9fdd-c6a660edb1f7'::uuid, 'Thailand'),  -- DPU Thayang FC
    ('f7c2cd97-9381-534f-a4d5-a0397574da43'::uuid, 'Thailand'),  -- Dome FC
    ('7c252df1-41d9-5d1e-b87f-2a5e285b99b6'::uuid, 'Thailand'),  -- Esan Fighter FC
    ('42800785-ae06-5700-ae49-eabdd24c92dd'::uuid, 'Thailand'),  -- Kamphaeng Phet
    ('6ccb0997-7e5b-527b-99a7-587a4d3d8feb'::uuid, 'Thailand'),  -- Karin United
    ('02121725-6278-565b-a8ce-f33297255822'::uuid, 'Thailand'),  -- Kasem Bundit
    ('a353a841-1cb6-5132-b2f8-bb7626e7940e'::uuid, 'Thailand'),  -- Kasem Bundit University
    ('6d6cc6e3-44cc-5d19-8139-a8b90dafcf52'::uuid, 'Thailand'),  -- Khonkaen FC
    ('798d33ba-f20a-52db-92d1-e842fb9ece74'::uuid, 'Thailand'),  -- Khonkaen FC
    ('69d624ef-881e-5491-9514-d0d2434e3d2c'::uuid, 'Thailand'),  -- Lopburi FC
    ('7e52a9f6-5cf2-56e4-b722-eeb2283024f2'::uuid, 'Thailand'),  -- MOF Customs United
    ('63d85c8a-a3b9-5040-9ec9-a748b7e8a395'::uuid, 'Thailand'),  -- Marines
    ('5603abeb-f55f-51b1-9ac2-19facc7bb98e'::uuid, 'Thailand'),  -- Muang Trang United
    ('84fc704a-48c0-54bb-af1b-1118ca612359'::uuid, 'Thailand'),  -- Nakhon Phanom United
    ('fcfc7ad7-f185-5cfd-b5dc-b698ffbdeacd'::uuid, 'Thailand'),  -- Nakhon Phanom United
    ('7e45933b-7882-5c18-9429-e3ee3c27b5ed'::uuid, 'Thailand'),  -- Nara United
    ('e64df44f-5d69-5e8f-8f36-169220467523'::uuid, 'Thailand'),  -- Nonthaburi United
    ('989b4598-16f5-554d-93c3-b1887a8f7992'::uuid, 'Thailand'),  -- Old Blood FC
    ('c7ed0a9a-01c9-54c1-a226-4da34dabb9ee'::uuid, 'Thailand'),  -- PTU Pathum Thani
    ('dc563f87-0ea2-5257-9a0e-73877ced9123'::uuid, 'Thailand'),  -- Padriew City
    ('ed9bc40c-86a6-5256-a770-aab4713667a9'::uuid, 'Thailand'),  -- Pattaya City
    ('1610f02a-4ff0-51fe-801a-4b092fd1f400'::uuid, 'Thailand'),  -- Phetchabun FC
    ('b0347e47-bc04-533d-b159-33543612ccd8'::uuid, 'Thailand'),  -- Phetchaburi
    ('8854461e-07a9-510e-9d10-7e6144ef8470'::uuid, 'Thailand'),  -- Phetchaburi FC
    ('069563b7-ec81-5db9-8135-cffbe01d45af'::uuid, 'Thailand'),  -- Phichit United
    ('16ff2784-416b-5a0c-bc12-da1a41380ec9'::uuid, 'Thailand'),  -- Phichit United
    ('4c997524-c572-5869-bb4d-2c3c21ac05ed'::uuid, 'Thailand'),  -- Phitsanulok
    ('6fe7cebe-6713-5019-84fa-5fcbca11ea2b'::uuid, 'Thailand'),  -- Phitsanulok FC
    ('875d9b2d-a022-5e9c-b1a0-850b228ecf25'::uuid, 'Thailand'),  -- Pluak Daeng United
    ('295f0008-5f87-5d4b-94ff-8a3b323f9f3d'::uuid, 'Thailand'),  -- Romklao United
    ('3f1af464-dc20-51ef-94b4-5b78b8da78a7'::uuid, 'Thailand'),  -- Romklao United
    ('52c7f02e-1139-5753-b11f-c8fa81576ef1'::uuid, 'Thailand'),  -- Royal Thai Fleet
    ('90376dfa-14cd-5790-9857-139574d6fbc4'::uuid, 'Thailand'),  -- Samui United
    ('eb45c4c9-538d-5b1a-bb0f-08c32b7a40ac'::uuid, 'Thailand'),  -- Samui United
    ('4fed963b-5db4-52de-b0fe-15b8a8d874a8'::uuid, 'Thailand'),  -- Samut Sakhon FC
    ('ce1680bc-56d2-5fc4-bba7-6c4a88ede65c'::uuid, 'Thailand'),  -- See Khwae City
    ('5e374aa1-4d10-504c-874b-94bc5ba7672b'::uuid, 'Thailand'),  -- Siam Navy FC
    ('42fd5f6e-8215-5da1-8696-58017824411f'::uuid, 'Thailand'),  -- Singbury Warriors
    ('775a830d-a302-5b57-9ca9-53585594c982'::uuid, 'Thailand'),  -- Surin City
    ('39bbcbcd-8336-5a18-8a93-9560ef4fcfe4'::uuid, 'Thailand'),  -- Surindra
    ('7c4f973a-1af5-5bdc-8a9b-528ca0ce0f86'::uuid, 'Thailand'),  -- Thap Luang United
    ('9ed19f25-fa16-5ee9-b13d-b856c044a0d4'::uuid, 'Thailand'),  -- Thap Luang United
    ('36b79b79-8172-5ea2-ad46-0b418442223b'::uuid, 'Thailand'),  -- Udon Banchan United
    ('0eebe771-3e94-54ee-b1a7-31c67f70d63f'::uuid, 'Thailand'),  -- Udon Banjan
    ('9c65b0ee-1612-59e9-8c11-00ffb4173f57'::uuid, 'Thailand'),  -- Udon United
    ('1f7deb4e-9db6-52d4-9fb4-0a2d7802781d'::uuid, 'Thailand'),  -- VRN Muangnont
    ('4651ae78-24df-52a2-8fbe-727fbc5401b3'::uuid, 'Thailand'),  -- Warin Chamrap
    ('73c65be6-00f2-53e7-97f0-0977ce5ab1c7'::uuid, 'Thailand'),  -- Warin Chamrap
    ('351f3dc8-01a6-58ed-a4ae-87527341db10'::uuid, 'Thailand'),  -- Yala
    ('dfc549df-952b-52e2-a805-f3267a75e05e'::uuid, 'Togo'),  -- ASCK
    ('afb8ff96-ecfc-5fc3-92d5-031b6e49e05d'::uuid, 'Togo'),  -- Binah
    ('917bb3fc-223f-59bc-a3fc-55263e5065ae'::uuid, 'Togo'),  -- Entente II
    ('98551014-cb5f-5e5b-8e3b-005a95435275'::uuid, 'Togo'),  -- Etoile Filante
    ('aa822c49-427c-55a8-ade1-4b23ed2a0048'::uuid, 'Togo'),  -- Gbohloe-Su
    ('9143fd58-9703-5474-91c5-b82304096d02'::uuid, 'Togo'),  -- Gomido
    ('f9999b34-6de8-5b95-844d-83af79d38019'::uuid, 'Togo'),  -- JCA
    ('fd0dc60e-9887-51d3-b4d4-bbff6303be11'::uuid, 'Togo'),  -- Kara (Tog)
    ('6da39be5-d714-520a-8a4e-dcb47a1dac93'::uuid, 'Togo'),  -- Sara Sport
    ('7d3189ae-3218-5413-87b0-0bf672c66159'::uuid, 'Togo'),  -- Semassi
    ('0ea885ee-313e-5784-9622-6a3d92a01592'::uuid, 'Togo'),  -- Tambo
    ('97209202-24c3-5b8b-929a-48e6f645b01e'::uuid, 'Togo'),  -- Unisport
    ('55075bfe-c16e-5989-b037-1e1697d51924'::uuid, 'Trinidad and Tobago'),  -- 1976 Phoenix FC
    ('c8aeb8c9-cfcc-57a3-87fc-fb8e0834282c'::uuid, 'Trinidad and Tobago'),  -- Carnbee/Mt. Pleasant
    ('210bea99-a28c-5208-9291-79fd1184ae4e'::uuid, 'Trinidad and Tobago'),  -- Central FC
    ('4ecd2b41-0c51-57a6-acf1-1ebc0535ad5c'::uuid, 'Trinidad and Tobago'),  -- Defence Force
    ('35d37c54-f2be-5ae8-87a2-de5e6ec8bc6d'::uuid, 'Trinidad and Tobago'),  -- Eagles FC
    ('c23f09f0-4ac5-5657-8352-522e134f2a4a'::uuid, 'Trinidad and Tobago'),  -- La Horquetta
    ('aed7ebbe-4b67-5ab9-960a-2bba9a555e5a'::uuid, 'Trinidad and Tobago'),  -- Morvant Caledonia Utd
    ('ccd3de17-f69d-5ae7-977f-4f0be987bdf1'::uuid, 'Trinidad and Tobago'),  -- Point Fortin
    ('5e907ad2-8f13-5a79-9fce-0dd548a0da63'::uuid, 'Trinidad and Tobago'),  -- Police
    ('48be7a7d-ada1-57eb-a1c1-44f7229f9f14'::uuid, 'Trinidad and Tobago'),  -- Port Of Spain
    ('6cff7262-059f-5e11-8776-949d3e304aca'::uuid, 'Trinidad and Tobago'),  -- QPCC
    ('9e0ede1d-562f-5211-83df-6b77e14cb0bd'::uuid, 'Trinidad and Tobago'),  -- San Juan Jabloteh
    ('1a557f41-ff2a-57fb-9f01-5afc0668296e'::uuid, 'Trinidad and Tobago'),  -- Sando
    ('b96fb1d9-5c7c-532c-b0d1-17d60b6ac9a8'::uuid, 'Tunisia'),  -- Avenir de La Marsa
    ('1278f26a-41f2-5ab5-9901-6f2d2d629eca'::uuid, 'Tunisia'),  -- CS Hammam-Lif
    ('7af5588a-887a-5526-af3b-11bcbb4e7753'::uuid, 'Tunisia'),  -- CS Sfaxien
    ('1bbf78a6-3b88-5273-92d9-7a469da144d3'::uuid, 'Tunisia'),  -- ES Beni-Khalled
    ('47a40a23-7754-59a7-9f89-52324f1ab8f4'::uuid, 'Tunisia'),  -- ES Hamam Sousse
    ('ab80feca-3188-597e-b4d6-db85b94ba52a'::uuid, 'Tunisia'),  -- Espérance
    ('f29d2c52-6e36-5932-8f20-7069309e8729'::uuid, 'Tunisia'),  -- Etoile du Sahel
    ('0c3df4a9-53d1-5650-bc90-9c319e7afa92'::uuid, 'Tunisia'),  -- JS Omrane
    ('2d5f0da9-8aea-5ad7-8360-462637f1624a'::uuid, 'Tunisia'),  -- Olympique Beja
    ('42c485dc-5065-5e86-8865-49494617cff6'::uuid, 'Tunisia'),  -- Olympique de Béja
    ('65854627-5080-5d2e-b204-7408a33f733e'::uuid, 'Tunisia'),  -- US Monastir
    ('6af29a0b-128f-55e2-b570-b68508322bdc'::uuid, 'Turkey'),  -- 1207 Antalyaspor W
    ('19730fe9-c636-5fbd-a470-812a26282a61'::uuid, 'Turkey'),  -- 24 Erzincanspor
    ('9164e2cd-b18b-5b1f-9c34-6bfb6713ef58'::uuid, 'Turkey'),  -- Adana 01 FK
    ('69dde050-eded-5e18-bdc3-a5d18850f1ac'::uuid, 'Turkey'),  -- Altay
    ('4b045150-854e-5457-b52c-bccd13317516'::uuid, 'Turkey'),  -- Amed SK W
    ('489199c9-d171-5c97-80c3-a8a1221659dd'::uuid, 'Turkey'),  -- Anadolu Üniversitesi
    ('fa2a17ef-4980-57e4-ba47-1cf058d52c49'::uuid, 'Turkey'),  -- Ankaragucu
    ('1ec0733b-e5f0-56fb-b0f7-75c9b1fd5b84'::uuid, 'Turkey'),  -- Bakirkoy W
    ('307c8507-ec5a-57e0-9ac1-3008508476b6'::uuid, 'Turkey'),  -- Besiktas W
    ('8cbea22e-0363-58c3-b9ae-57c223a22302'::uuid, 'Turkey'),  -- Bursa Yıldırımspor
    ('06d134a7-4573-5cfc-8703-ea2d87ac2052'::uuid, 'Turkey'),  -- Cekmekoy W
    ('58573f60-9172-5b4b-893e-354bec99ce98'::uuid, 'Turkey'),  -- Düzyurtspor
    ('53f38d6d-4962-585d-bf84-e5e4ab51ed89'::uuid, 'Turkey'),  -- Erciyes 38
    ('003d7526-d5fa-52bf-add7-614faf55df69'::uuid, 'Turkey'),  -- Eskişehirspor
    ('2e3d1f58-4fde-568d-a083-1e8f249ee7f4'::uuid, 'Turkey'),  -- Fenerbahce W
    ('6d843164-4615-5ba3-a988-ef20352ed644'::uuid, 'Turkey'),  -- Fomget GSK W
    ('3bf59265-f164-50e5-b73d-fbd073b6875d'::uuid, 'Turkey'),  -- Galatasaray W
    ('3b2d5ce5-42bf-541c-bd63-7e2e3762cf25'::uuid, 'Turkey'),  -- Giresun W
    ('1b8860be-15f3-5005-9dca-f9dc3d736937'::uuid, 'Turkey'),  -- Giresunspor
    ('7462a7c8-36cb-5061-a4bd-a4e4339ca0e7'::uuid, 'Turkey'),  -- Hakkarigucu Spor W
    ('023b05ed-731b-5594-bd0e-d50fd557d236'::uuid, 'Turkey'),  -- Haymanaspor W
    ('4fed771b-4967-55c4-b873-43aa18f417d7'::uuid, 'Turkey'),  -- Kahramanmaras Istiklalspor
    ('7b9e9318-6d33-599a-a3af-f47d40f06b59'::uuid, 'Turkey'),  -- Karacabey Belediye Spor
    ('87b85b02-b340-5425-9046-3d891c623b34'::uuid, 'Turkey'),  -- Karşıyaka
    ('1964f4c3-1b89-5b74-9903-65177a0ad3f9'::uuid, 'Turkey'),  -- Kayseri Kadin W
    ('7bd098ab-c03b-58c9-b6a3-929cd75d2019'::uuid, 'Turkey'),  -- Keciorengucu
    ('dda6d540-6a2f-5216-b1b2-c880a051384c'::uuid, 'Turkey'),  -- Kirikkale FK
    ('6d627491-c325-50ee-9701-1d7aee6abb88'::uuid, 'Turkey'),  -- Malatya Yesilyurt Belediyespor
    ('96640d72-d4a6-5bc9-9a4f-0ebeb511d881'::uuid, 'Turkey'),  -- Musspor
    ('8b53a2e4-95a4-5297-a36d-de3f984256c1'::uuid, 'Turkey'),  -- Orduspor 1967
    ('357bd8b0-0222-5044-9ee7-409af9f644f2'::uuid, 'Turkey'),  -- Serik Spor
    ('a371cac3-48ed-52b1-8afb-c8634982eb71'::uuid, 'Turkey'),  -- Silivrispor
    ('8ec84411-e709-562c-9cc2-60b5665ce644'::uuid, 'Turkey'),  -- Sivasspor
    ('75282916-e19d-5ff7-8d08-4c8161b8748f'::uuid, 'Turkey'),  -- Sultanbeyli Gucu W
    ('c0ed6dfd-ef6f-528a-8cce-ff33fe997433'::uuid, 'Turkey'),  -- Trabzonspor W
    ('f66529f3-46b9-5b40-b0c2-268ce13d73aa'::uuid, 'Turkey'),  -- Unye Kadin W
    ('60bc325c-5f49-5115-ba05-0ee339d842bc'::uuid, 'Turkey'),  -- Van Spor Kulübü
    ('a6dd7b72-aa29-524c-a820-8355aedefbe0'::uuid, 'Turkey'),  -- Yuksekova W
    ('41822b39-f48e-5d06-8952-ee0e0d2927f0'::uuid, 'USA'),  -- AV Alta
    ('682fe703-2e9b-59fe-a3a3-17e2dc4da275'::uuid, 'USA'),  -- Atlanta United II
    ('b3171cde-1473-510a-a5a6-ecf097f07b9f'::uuid, 'USA'),  -- Austin Bold
    ('63001e43-28b0-50e8-a59e-c29e66e46115'::uuid, 'USA'),  -- Austin FC II
    ('38017135-e6a7-5bc4-965e-04eb38cbc7ec'::uuid, 'USA'),  -- Austin II
    ('be69de88-2ce1-547f-8ed6-9ae4b28d3171'::uuid, 'USA'),  -- Bay FC (W)
    ('1d427053-0974-56be-a5f9-629c7ad82222'::uuid, 'USA'),  -- Chattanooga FC
    ('decc37bd-916c-5eba-971d-f816146d8be9'::uuid, 'USA'),  -- Columbus Crew 2
    ('4496719e-51b0-57dc-abe5-be874978bd59'::uuid, 'USA'),  -- Columbus Crew II
    ('2c56735f-01ef-5c3e-801a-ee0448b12174'::uuid, 'USA'),  -- Connecticut United
    ('2e8d6bbf-94c7-5676-917c-0f55424a4446'::uuid, 'USA'),  -- Connecticut United
    ('068c25b5-8465-5260-a459-0ffc724d901c'::uuid, 'USA'),  -- Cosmos
    ('b4115f94-5e78-539a-83f2-ae7091fd46f7'::uuid, 'USA'),  -- Crown Legacy
    ('63cc17dc-dc6b-5fbc-a154-7f5f2b26ab4a'::uuid, 'USA'),  -- Crown Legacy FC
    ('1a473960-1554-5c7c-ab07-c04784035500'::uuid, 'USA'),  -- Fort Wayne
    ('1767a7ab-98e3-511e-bed0-044550692598'::uuid, 'USA'),  -- Houston Dynamo 2
    ('56773df8-3e08-5d70-a52c-3e651c821f90'::uuid, 'USA'),  -- Houston Dynamo II
    ('dcb32a26-d7ff-519a-849a-d60b5e87c01a'::uuid, 'USA'),  -- Huntsville City FC
    ('04378caa-0aec-5a76-aa45-7d2a2c59c896'::uuid, 'USA'),  -- Indy Eleven
    ('8c1fcd0a-7e43-5040-be92-05282daf5462'::uuid, 'USA'),  -- Los Angeles FC II
    ('f5b5e3c5-b62a-5d09-a86b-b8150b826246'::uuid, 'USA'),  -- Minnesota United 2
    ('bb49a322-1607-5313-b599-e52857086c50'::uuid, 'USA'),  -- Minnesota United II
    ('73bf2490-7572-5f94-8b9b-b137b13e0d8d'::uuid, 'USA'),  -- New England II
    ('f9648aa7-c3a0-57cd-8cae-75cbd6534aaa'::uuid, 'USA'),  -- New England Revolution II
    ('bfc54dd6-9ad8-588d-9105-8651d9e353c1'::uuid, 'USA'),  -- New York City FC II
    ('65a33626-f0d6-5729-96f8-132c33e945a0'::uuid, 'USA'),  -- New York City II
    ('fe0daf21-574b-5732-94e7-386b8ef9ba58'::uuid, 'USA'),  -- New York Cosmos
    ('a33f53da-aa95-58b1-b0a6-cb69d1b4e271'::uuid, 'USA'),  -- North Carolina FC
    ('13c1d65f-dcb2-5119-a7f4-588606edc0a7'::uuid, 'USA'),  -- OKC Energy FC
    ('78dbd9eb-450d-5d3f-b425-a04aa44a8b55'::uuid, 'USA'),  -- Orlando Pride (W)
    ('98abd238-1a2a-5229-9a75-a0f536f56e29'::uuid, 'USA'),  -- Philadelphia Union II
    ('64e03def-7f9e-5729-8fbf-f590fc73e2de'::uuid, 'USA'),  -- Portland Hearts of Pine
    ('ef518bee-8947-5ac1-8fea-573489429747'::uuid, 'USA'),  -- Portland Timbers 2
    ('dfe6a1da-352d-59f2-8437-63c9221ca4a5'::uuid, 'USA'),  -- Portland Timbers II
    ('79aac5ff-350b-50e6-8f95-634d47bb8d73'::uuid, 'USA'),  -- Real Monarchs SLC
    ('6215d4c9-0067-5aa8-9e76-ce5b43a8162c'::uuid, 'USA'),  -- Reno 1868 FC
    ('be361449-740b-5558-a576-6dddbfb8ac63'::uuid, 'USA'),  -- Richmond Kickers
    ('47ca7552-2eb8-579a-8b9a-67588d4c1833'::uuid, 'USA'),  -- Saint Louis FC
    ('62dfaf09-8be3-5c25-9318-960dacb1e84c'::uuid, 'USA'),  -- San Jose Earthquakes II
    ('b783966f-0fca-5411-a8d2-6b072b70dcee'::uuid, 'USA'),  -- San Jose Earthquakes II
    ('7177db39-de10-517f-8864-b92f34c774f1'::uuid, 'USA'),  -- Sarasota Paradise
    ('35fdf52f-cdfb-521a-aa61-8d0163e3623f'::uuid, 'USA'),  -- Sporting Kansas City II
    ('3c35744e-e132-50bb-af17-d5a7498b5c5a'::uuid, 'USA'),  -- St. Louis City 2
    ('be910355-6433-58b9-8028-0eb45923d087'::uuid, 'USA'),  -- St. Louis City II
    ('09f9e01e-1115-5615-bc2f-c2679d790ef2'::uuid, 'USA'),  -- Tacoma Defiance
    ('45141464-68a5-5f8e-b3f2-8c5a8d1b72b3'::uuid, 'USA'),  -- Tacoma Defiance
    ('944c7a9d-2347-59e0-b483-6a721b04129b'::uuid, 'USA'),  -- Union Omaha
    ('0031a39e-2508-5638-93fd-49d731f553d9'::uuid, 'USA'),  -- Ventura County
    ('67617d6b-e1ad-5866-9346-203c0015cbb7'::uuid, 'USA'),  -- Westchester SC
    ('67ab21e3-39d3-5059-afbf-5aba31a1ec20'::uuid, 'USA'),  -- Westchester SC
    ('4dee900a-788f-529f-b635-b4d7ebaf6025'::uuid, 'Uganda'),  -- Amus College
    ('c96ba11d-fdb6-514c-a8e4-da2643edb490'::uuid, 'Uganda'),  -- Buwambo
    ('101ca90c-787a-5a44-a676-a2e5d39a8219'::uuid, 'Uganda'),  -- Calvary
    ('37d20410-0f17-5f21-bb45-aa578b279f0e'::uuid, 'Uganda'),  -- Catda
    ('2d47669f-dbc2-55f4-b5ab-66a183a9dacc'::uuid, 'Uganda'),  -- Iganga United
    ('53c42838-3cde-500b-be0c-60fde0a3e293'::uuid, 'Uganda'),  -- Kaaro Karungi
    ('38fdcfbe-8da6-5e3d-a8f0-908c150aaa41'::uuid, 'Uganda'),  -- Kiyinda Boys
    ('66c5d69e-0fe5-5367-be67-3e3c4fd63b46'::uuid, 'Uganda'),  -- Onduparaka
    ('3f587d71-4061-5aed-9e67-66794840994f'::uuid, 'Uganda'),  -- Paidha Black Angels
    ('e9f1b28c-8a31-59b9-bd66-e90fa72b8576'::uuid, 'Uganda'),  -- Pakwach Young Stars
    ('1642bc51-1340-5737-8574-28dc1c50f610'::uuid, 'Uganda'),  -- Rwenzori Lions
    ('e8a54758-2e30-55e2-8ba8-c7dcbe78e660'::uuid, 'Uganda'),  -- Volcanoes
    ('7cd57909-b527-59df-9b0f-5c67dd613237'::uuid, 'Uganda'),  -- Young Elephant Academy
    ('fb7ac692-b55f-5f6b-a704-071917216093'::uuid, 'Ukraine'),  -- Bukovyna U21
    ('82eb1315-2b64-5416-bd13-832a066cc146'::uuid, 'Ukraine'),  -- Ch. Odesa U21
    ('d4f646b2-cbf3-519d-b1ca-8111979e3c02'::uuid, 'Ukraine'),  -- Dyn. Kyiv U21
    ('85cb59ab-7c77-585a-acc5-89fbca0c7448'::uuid, 'Ukraine'),  -- Epitsentr U21
    ('683f8958-d104-53f5-89df-5141c6decf76'::uuid, 'Ukraine'),  -- FC Kharkiv U21
    ('426f7a85-eea7-5dca-b0fb-f07d54dfde7c'::uuid, 'Ukraine'),  -- Karpaty Lviv U21
    ('8f3b4fce-7d9d-588c-a3cf-ab2a25287e9f'::uuid, 'Ukraine'),  -- Kolos Kovalivka U21
    ('582c6d35-e56c-5089-a9b6-7a8b6d69eddb'::uuid, 'Ukraine'),  -- Kryvbas U21
    ('51b02311-2f94-52d7-9512-539774511877'::uuid, 'Ukraine'),  -- Kudrivka U21
    ('f9768f21-4d23-507a-9739-a56113f8a946'::uuid, 'Ukraine'),  -- LNZ Cherkasy U21
    ('264a799b-7f68-5d6e-abdd-fb0ce74e1669'::uuid, 'Ukraine'),  -- Livyi Bereg U21
    ('5eff0777-128c-5c09-baed-2294ade1f380'::uuid, 'Ukraine'),  -- Obolon U21
    ('783f8673-0fa6-5564-b82a-338b83777269'::uuid, 'Ukraine'),  -- Polissya Zhytomyr U21
    ('9bc392ae-cedf-5da7-b9ec-842ddc862bea'::uuid, 'Ukraine'),  -- Shakhtar Donetsk U21
    ('6b17314b-ae7c-5292-b1ab-95b0a2c67f46'::uuid, 'Ukraine'),  -- Veres Rivne U21
    ('6308cf64-09fa-552d-9d28-daefcca05f50'::uuid, 'Ukraine'),  -- Zorya U21
    ('94f0bb74-524c-5009-80da-902ad11d21b4'::uuid, 'Uruguay'),  -- Atenas
    ('3131f879-ef29-5e8e-981f-7940ca91d225'::uuid, 'Uruguay'),  -- Bristol FC
    ('f3653019-dc91-5703-980c-20a06090c260'::uuid, 'Uruguay'),  -- Colon
    ('58f080da-1d9c-50f4-b2a1-fd2be4faf525'::uuid, 'Uruguay'),  -- Deportivo Colonia
    ('8c1d83ac-09e6-573f-9cac-382ca7d96534'::uuid, 'Uruguay'),  -- Melo Wanderers
    ('d1aa5ea0-b164-542d-9027-993b3d3b3375'::uuid, 'Uruguay'),  -- Rincon FC
    ('f7026039-8376-5563-affd-6b10af6a6ebe'::uuid, 'Venezuela'),  -- Academia Puerto Cabello
    ('768e76af-7147-585b-b73c-90fc50496204'::uuid, 'Venezuela'),  -- Estudiantes Mérida
    ('dd6e9bda-fafc-5a73-bcd5-8a3f6044b7cf'::uuid, 'Venezuela'),  -- Rayo Zuliano
    ('e05afe0b-f649-55bd-bebd-d5931a027304'::uuid, 'Venezuela'),  -- Trujillanos FC
    ('a089a38b-75e1-5538-8d00-937180cd508a'::uuid, 'Venezuela'),  -- UCV
    ('6d707079-400d-5d78-8a17-db64103803f2'::uuid, 'Venezuela'),  -- Universidad Central
    ('c2eb146e-d9ec-5637-99f2-f404658d79cf'::uuid, 'Vietnam'),  -- Bac Ninh
    ('219a35fc-db65-5db4-95fc-84c46c13845b'::uuid, 'Vietnam'),  -- Cong An Ha Noi
    ('6a24527a-53ab-59b6-8a07-92da67ea715d'::uuid, 'Vietnam'),  -- Da Nang
    ('a41e4078-1c1f-5e5e-8324-0270c662b980'::uuid, 'Vietnam'),  -- Gia Lai
    ('1fa733c9-f2d8-5d0b-952b-de643cd4f4b5'::uuid, 'Vietnam'),  -- Hai Phong
    ('632fc15d-d930-53c6-b1b7-00b1a0508120'::uuid, 'Vietnam'),  -- Hanoi FC
    ('fffc6656-0308-5ef4-823d-817ea975824b'::uuid, 'Vietnam'),  -- Ho Chi Minh
    ('1eb2033a-11f5-5314-9956-3ba5dd5fd69e'::uuid, 'Vietnam'),  -- Hong Linh Ha Tinh
    ('56751cf4-23a7-5daf-8b75-cd6fe4a9766f'::uuid, 'Vietnam'),  -- Hue
    ('d4776caa-f364-5af5-902d-bed2abade7e6'::uuid, 'Vietnam'),  -- Nam Dinh
    ('f361356d-ec6c-55ed-8132-17ec0a3018c4'::uuid, 'Vietnam'),  -- Ninh Bình Club
    ('0c028d2b-b218-5d7f-ac0e-91ecb7499d34'::uuid, 'Vietnam'),  -- PVF-CAND
    ('fed98d32-97af-5c2a-b8c9-eb502be18e4e'::uuid, 'Vietnam'),  -- Phu Dong Ninh Binh
    ('5bebddaf-bf88-584a-b88c-d4323b79d67c'::uuid, 'Vietnam'),  -- Saigon FC
    ('95452d9a-3ca8-5ff1-955d-91efc204c9a3'::uuid, 'Vietnam'),  -- Song Lam Nghe An
    ('5f5d3f83-b2ad-512e-9dc1-edeab0d60f84'::uuid, 'Vietnam'),  -- Than Quang Ninh
    ('acb9ff14-9f4f-55ed-aeb3-a53a16ed0306'::uuid, 'Vietnam'),  -- Thanh Hoa
    ('bf1a8ecf-151e-55f2-8be3-44689b607ae1'::uuid, 'Vietnam'),  -- Truong Tuoi Dong Nai
    ('5d18a845-e4d7-5f61-9146-b058df2cef0d'::uuid, 'Vietnam'),  -- Trường Tươi Đồng Nai
    ('5085443e-068e-5fed-ba0c-8e9609d01c6b'::uuid, 'Wales'),  -- Aberystwyth W
    ('918ff05c-4afc-5398-b107-29b868e99a15'::uuid, 'Wales'),  -- Barry W
    ('eecc085a-9db6-59c7-8a7e-0f639eca6b1b'::uuid, 'Wales'),  -- Briton Ferry W
    ('8e1fa3df-df37-5fe1-920d-e8af481aa6a8'::uuid, 'Wales'),  -- Llangennech
    ('af2e24d1-f5ea-5f9c-b5d1-37faa486cc63'::uuid, 'Wales'),  -- Rockspur
    ('1e006879-af3a-535a-b458-9fa22dd43c5d'::uuid, 'Wales')  -- TNS W
) AS v(team_id, country)
WHERE t.team_id = v.team_id
  AND coalesce(t.country, '') IN ('', 'Unknown', 'World');

-- Correct 5 mis-numbered domestic league divisions causing external prediction COMPETITION_MISMATCH.
UPDATE football.product_competitions c
SET division = v.division,
    updated_at = statement_timestamp()
FROM (VALUES
    ('bff7784e-280e-5a76-bf52-716b1fa2e213'::uuid, 2),  -- 2. Liga (Austria)
    ('8ed4b405-e1dd-5e47-ab30-78251c4407e8'::uuid, 2),  -- Super League 2 (Greece)
    ('b206d261-3b6f-5e32-94c1-30131494160f'::uuid, 2),  -- Liga II (Romania)
    ('8ef28194-e197-527d-b745-23d5c9ae6aea'::uuid, 2),  -- Challenge League (Switzerland)
    ('fff47edc-b722-5be8-9d48-891761340100'::uuid, 3)   -- 3. Liga (Germany)
) AS v(competition_id, division)
WHERE c.competition_id = v.competition_id
  AND c.division = 1;

-- +goose Down
-- Irreversible data backfill; previous empty countries and mis-numbered divisions are not restored.
