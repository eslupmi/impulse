// Utility functions for URL handling

// Get the base URL with HTTP prefix if it exists
function getBaseUrl() {
    const currentPath = window.location.pathname;
    
    // Extract the prefix by removing the last segment (usually empty or the current page)
    const pathSegments = currentPath.split('/').filter(segment => segment !== '');
    
    // If we're on a page like /impulse/, the prefix is /impulse
    // If we're on a page like /impulse/index.html, the prefix is still /impulse
    // If we're on /, there's no prefix
    if (pathSegments.length > 0) {
        // Check if the last segment looks like a file (has extension) or is empty
        const lastSegment = pathSegments[pathSegments.length - 1];
        if (lastSegment.includes('.') || lastSegment === '') {
            // Remove the last segment if it's a file or empty
            pathSegments.pop();
        }
    }
    
    return pathSegments.length > 0 ? '/' + pathSegments.join('/') : '';
}

function parseWeekStart(weekStart) {
    const weekStartMap = {
        'Mon': 1, '1': 1,
        'Tue': 2, '2': 2,
        'Wed': 3, '3': 3,
        'Thu': 4, '4': 4,
        'Fri': 5, '5': 5,
        'Sat': 6, '6': 6,
        'Sun': 0, '0': 0, '7': 0
    };
    if (!(weekStart in weekStartMap)) {
        throw new Error(`Invalid week_start: ${weekStart}`);
    }
    return weekStartMap[weekStart];
}

function showError(message) {
    const notification = document.createElement('div');
    notification.className = 'overlap-notification';
    notification.textContent = message;
    document.body.appendChild(notification);
    setTimeout(() => notification.classList.add('show'), 10);
    setTimeout(() => {
        notification.classList.remove('show');
        notification.classList.add('hide');
        setTimeout(() => notification.remove(), 300);
    }, 4000);
}

// Export for use in other modules
export { getBaseUrl, parseWeekStart, showError };
