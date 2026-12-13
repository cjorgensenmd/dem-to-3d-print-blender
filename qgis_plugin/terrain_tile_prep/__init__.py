def classFactory(iface):
    from .plugin import TerrainTilePrepPlugin
    return TerrainTilePrepPlugin(iface)
