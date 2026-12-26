const savedConditions = new WeakMap();

export function mountCondition(container, step) {
    // Keep existing Enterprise metadata for round-tripping, without displaying a condition control.
    savedConditions.set(container, step?.if);
}

export function readStepMetadata(container) {
    const expression = savedConditions.get(container);
    return expression == null ? {} : {if: expression};
}

export function conditionText() {
    return '';
}
