SEMICIRCLE_TO_DEG: float = 180 / 2**31
EARTH_RADIUS_KM: float = 6371.0

# Colormap node lists: [(position, (R, G, B, A)), ...]
# Orange — frequency: dark orange → amber → yellow → cream
CMAP_COUNT_NODES = [
    (0.00, (0.00, 0.00, 0.00, 0.00)),
    (0.01, (0.40, 0.10, 0.00, 0.55)),
    (0.20, (0.99, 0.30, 0.01, 0.80)),
    (0.50, (1.00, 0.65, 0.00, 0.92)),
    (0.80, (1.00, 0.92, 0.20, 0.97)),
    (1.00, (1.00, 1.00, 0.80, 1.00)),
]
