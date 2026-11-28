from app.services.onec_schema import order_schema


def test_schema_diagnostics_returns_only_published_order_and_stock_field_names():
    xml = b'''<Schema xmlns="http://docs.oasis-open.org/odata/ns/edm">
    <EntityType Name="Document_Order"><Property Name="Customer" Type="Edm.String"/></EntityType>
    </Schema>'''
    assert order_schema(xml) == {}
    xml = '''<Schema><EntityType Name="Document_ЗаказКлиента">
    <Property Name="Posted" Type="Edm.Boolean"/>
    <Property Name="Товары" Type="Collection(Row)"/>
    </EntityType><EntityType Name="Catalog_Пользователи">
    <Property Name="Пароль" Type="Edm.String"/></EntityType></Schema>'''.encode()
    assert order_schema(xml) == {'Document_ЗаказКлиента': {
        'Posted':'Edm.Boolean', 'Товары':'Collection(Row)'}}
