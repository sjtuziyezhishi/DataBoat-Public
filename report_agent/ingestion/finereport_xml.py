"""FineReport CDATA decoding, matching the installed official XML reader.

XMLVersion.isAfterCPT_XML_Version uses >=20091127. The CDATA codec uses
]A -> ] for modern documents, ]]A -> ]] for older documents. Only CDATA
character events are decoded; plain XML text must remain unchanged.
No CPT classes, scripts, SQL, macros or Java hooks are instantiated.
"""
from xml.parsers import expat
import xml.etree.ElementTree as ET


def parse_finereport_xml(raw):
    builder=ET.TreeBuilder();parser=expat.ParserCreate();state={'cdata':False,'modern':None}
    def start(name,attrs):
        if state['modern'] is None:
            version=attrs.get('xmlVersion')
            if version is None:state['modern']=False
            elif version.isdigit():state['modern']=int(version)>=20091127
            else:raise ValueError('Unsupported FineReport XML version')
        builder.start(name,attrs)
    def text(value):
        if state['cdata']:
            # Expat may split character callbacks; buffering CDATA is necessary
            # because the two-character escape can span callback boundaries.
            state['buffer'].append(value)
        else:builder.data(value)
    def begin():state.update(cdata=True,buffer=[])
    def end():
        value=''.join(state.pop('buffer'))
        builder.data(value.replace(']A',']') if state['modern'] else value.replace(']]A',']]'))
        state['cdata']=False
    def reject(*args):raise ValueError('DTD/entity declarations are forbidden')
    parser.StartElementHandler=start;parser.EndElementHandler=builder.end
    parser.CharacterDataHandler=text;parser.StartCdataSectionHandler=begin;parser.EndCdataSectionHandler=end
    parser.StartDoctypeDeclHandler=reject;parser.EntityDeclHandler=reject
    try:parser.Parse(raw,True)
    except expat.ExpatError as error:raise ET.ParseError(str(error)) from error
    return builder.close()
